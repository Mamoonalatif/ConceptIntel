"""Graph revision workflow, steps 2-4 - AI-pipeline revisions: persist a proposed diff
(create_revision), teacher review (teacher_review), coordinator decision with the merge into
Neo4j (coordinator_decide) and the merge itself (merge_diff_into_graph). The merge is the only
place unreviewed pipeline output ever reaches the graph database."""
import logging
import threading
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.database.models import Course, GraphBuildJob, GraphRevision
from app.knowledge_graph.services import neo4j_service
from app.content_processing.schemas import GraphDiff
from app.notifications.service import create_notification
from app.notifications.types import NotificationType

logger = logging.getLogger("conceptintel.graph_revision")


def create_revision(db: Session, job: GraphBuildJob, catalog_id: int, diff: GraphDiff) -> GraphRevision:
    """Persists a proposed diff as PendingTeacherReview. Nothing is written to Neo4j."""
    is_initial = len(neo4j_service.get_existing_concept_names(catalog_id)) == 0

    revision = GraphRevision(
        job_id=job.id,
        catalog_id=catalog_id,
        is_initial=is_initial,
        diff_json=diff.model_dump_json(),
        submitted_by_teacher_id=job.triggered_by_teacher_id,
        status="PendingTeacherReview",
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)
    return revision


def teacher_review(db: Session, revision_id: int, teacher_id: int, action: str,
                    edited_diff: GraphDiff = None, notes: str = None,
                    revision: GraphRevision = None, job: GraphBuildJob = None) -> GraphRevision:
    """
    The teacher who uploaded the material (or any teacher of the course) reviews the
    proposed diff - confirming it (optionally after editing it) sends it on to the
    course coordinator for final approval; rejecting it ends the revision here.
    """
    # The route may already have loaded these (each query is a ~0.3s round trip to the remote database).
    revision = revision or db.query(GraphRevision).filter(GraphRevision.id == revision_id).first()
    if not revision:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Revision not found")
    if revision.status != "PendingTeacherReview":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Revision is not awaiting teacher review (current status: {revision.status})."
        )

    job = job or db.query(GraphBuildJob).filter(GraphBuildJob.id == revision.job_id).first()

    if action == "reject":
        revision.status = "Rejected"
        if job:
            job.status = "Rejected"
    elif action == "confirm":
        if edited_diff is not None:
            revision.diff_json = edited_diff.model_dump_json()
        revision.status = "PendingCoordinatorApproval"
        if job:
            job.status = "AwaitingCoordinatorApproval"
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="action must be 'confirm' or 'reject'.")

    revision.teacher_reviewed_by_id = teacher_id
    revision.teacher_reviewed_at = datetime.utcnow()
    revision.teacher_edit_notes = notes

    db.commit()
    db.refresh(revision)
    return revision


def coordinator_decide(db: Session, revision_id: int, approve: bool, coordinator_id: int, notes: str = None) -> GraphRevision:
    """
    Final step. On approval, the diff is actually merged into Neo4j here - this is
    the only place unreviewed pipeline output ever reaches the graph database.
    """
    revision = db.query(GraphRevision).filter(GraphRevision.id == revision_id).first()
    if not revision:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Revision not found")
    if revision.status != "PendingCoordinatorApproval":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Revision is not awaiting coordinator approval (current status: {revision.status})."
        )

    if approve:
        diff = GraphDiff.model_validate_json(revision.diff_json)
        merge_diff_into_graph(revision.catalog_id, diff)
        revision.status = "Approved"

        # Tagging concepts with CLOs makes an AI call and used to take minutes, so it runs after the coordinator
        # has their answer (see _tag_concepts_in_background). A catalog with no CLOs, or an AI failure, must not
        # block or undo the graph merge.
        _tag_concepts_in_background(revision.catalog_id)

        job = db.query(GraphBuildJob).filter(GraphBuildJob.id == revision.job_id).first()
        if job:
            job.status = "Merged"
            # The merged graph is keyed on catalog_id, so it becomes visible to EVERY
            # course section teaching this subject - not just the one that happened to
            # trigger the job. Flag them all, otherwise a sibling section shows
            # "Pending" forever while already serving the approved graph.
            db.query(Course).filter(Course.catalog_id == revision.catalog_id).update(
                {"graph_status": "Approved"}, synchronize_session=False
            )
            if job.course_id:
                course = db.query(Course).filter(Course.id == job.course_id).first()
                if course:
                    course.graph_status = "Approved"
    else:
        revision.status = "Rejected"
        job = db.query(GraphBuildJob).filter(GraphBuildJob.id == revision.job_id).first()
        if job:
            job.status = "Rejected"

    revision.coordinator_id = coordinator_id
    revision.coordinator_decision_at = datetime.utcnow()
    revision.coordinator_notes = notes

    db.commit()
    db.refresh(revision)

    # Tell the teacher who submitted it. Without this a rejection is completely
    # silent - the teacher has no way to learn their graph was turned down, or why.
    # Best-effort: a notification failure must not undo an already-merged graph.
    try:
        recipient_id = revision.submitted_by_teacher_id or revision.teacher_reviewed_by_id
        if recipient_id:
            note_suffix = f" Coordinator's note: {notes}" if notes else ""
            if approve:
                create_notification(
                    db, recipient_id, NotificationType.GRAPH_REVISION_APPROVED,
                    title="Concept graph approved",
                    message=f"Your proposed concepts were approved and merged into the shared concept graph.{note_suffix}",
                    link="/teacher",
                )
            else:
                create_notification(
                    db, recipient_id, NotificationType.GRAPH_REVISION_REJECTED,
                    title="Concept graph rejected",
                    message=f"Your proposed concepts were not approved by the course coordinator.{note_suffix}",
                    link="/teacher",
                )
    except Exception as e:
        print(f"Warning: failed to notify teacher of revision {revision.id} decision: {e}")

    return revision


def _tag_concepts_in_background(catalog_id: int) -> None:
    """Auto-tags newly merged concepts with the catalog's CLOs on its own thread and database session."""
    def work():
        from app.database.connection import SessionLocal
        db = SessionLocal()
        try:
            from app.outcomes.services import auto_tag_untagged_concepts
            auto_tag_untagged_concepts(db, catalog_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("CLO auto-tagging skipped for catalog %s after merge: %s", catalog_id, e)
        finally:
            db.close()
    threading.Thread(target=work, daemon=True).start()


def merge_diff_into_graph(catalog_id: int, diff: GraphDiff) -> None:
    """Writes an approved diff's concepts and prerequisite relationships into Neo4j.

    Two batched statements, not one round trip per item: the graph database is
    remote, so a large revision (79 concepts + 117 links) issued individually took
    ~56s and blew straight past the frontend's HTTP timeout - the coordinator was
    shown a failure for a merge that was still running. See the bulk methods in
    knowledge_graph/services.py.

    Nodes are still written before relationships, since a PREREQUISITE can only be
    matched once both of its endpoints exist.
    """
    concept_rows = [
        {
            "name": item.name,
            "description": item.description,
            "difficulty": item.difficulty,
            "importance_score": item.importance_score,
            "learning_outcomes": item.learning_outcomes,
            "depth": item.depth,
        }
        for item in diff.concepts
    ]
    neo4j_service.create_concept_nodes_bulk(catalog_id, concept_rows)

    relationship_rows = [
        {"source_name": prereq_name, "target_name": item.name}
        for item in diff.concepts
        for prereq_name in item.prerequisites
    ]
    neo4j_service.create_prerequisite_relationships_bulk(catalog_id, relationship_rows)
    if diff.prerequisite_notes:
        neo4j_service.set_prerequisite_notes_bulk(catalog_id, [n.model_dump() for n in diff.prerequisite_notes])

    # Typed relations (PART_OF / EXAMPLE_OF / CONTRASTS_WITH / RELATED_TO) - need both concept nodes to exist.
    if diff.relations:
        neo4j_service.create_concept_relations_bulk(
            catalog_id, [{"source": r.source, "target": r.target, "type": r.type} for r in diff.relations])

    # Chapter -> Topic -> Concept layer (chapter-aware runs only). Order matters: the
    # Chapter/Topic nodes and the Concept nodes above must exist before the links and
    # contexts that MATCH them.
    if diff.chapters:
        neo4j_service.merge_outline_hierarchy_bulk(
            catalog_id,
            [{"number": c.number, "title": c.title, "topics": [{"name": t.name, "extra": t.extra} for t in c.topics]}
             for c in diff.chapters],
        )
        neo4j_service.link_topic_concepts_bulk(
            catalog_id,
            [{"chapter_number": l.chapter_number, "topic_name": l.topic_name, "concept_name": l.concept_name}
             for l in diff.topic_links],
        )
        neo4j_service.upsert_chapter_contexts_bulk(
            catalog_id,
            [{"concept_name": c.concept_name, "chapter_number": c.chapter_number, "summary": c.summary,
              "learning_outcomes": c.learning_outcomes, "adds_nothing": c.adds_nothing,
              "evidence": c.evidence, "evidence_section": c.evidence_section}
             for c in diff.chapter_contexts],
        )
