"""Background execution of a content-generation request.

Runs inside FastAPI's BackgroundTasks, the same mechanism the upload pipeline uses,
so no extra infrastructure is required to make generation asynchronous.

WHY THE STAGE STRING MATTERS
----------------------------
The job writes a human-readable `stage` before each slow step. A modal that says
"Finding relevant course material" and then "Writing 8 flashcards" tells a teacher
that something is happening and roughly how far along it is; a spinner tells them
nothing, and after 60 seconds of nothing people reload and lose the work. Each stage
is committed immediately so the polling endpoint can actually see it.

FAILURE IS A RESULT, NOT AN EXCEPTION
-------------------------------------
Nothing here is allowed to raise into the background-task runner, because a task that
dies leaves the job stuck on "Running" forever with no way for the teacher to find
out. Every failure path ends with the job marked Failed, the reason stored, and a
notification sent.
"""
import json
from app.rubric_templates import service as rubric_service
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from app.core.depth import instruction as _depth_instruction
from app.content_generation import service as generation_service
from app.content_processing.pipeline_service import get_course_outline_text
from app.database.connection import SessionLocal
from app.database.models import ContentGenerationJob, Course, GeneratedContent, CLO, User
from app.knowledge_graph.services import neo4j_service
from app.notifications.service import create_notification
from app.notifications.types import NotificationType
from app.rag.retrieval import format_excerpts, retrieve_for_concept, retrieve_or_raise, GroundingError, USE_MATERIAL_REQUIRED_MESSAGE

# How many concepts one item may cover (a whole term is ~13 weeks), and how many course excerpts it is grounded on.
MAX_CONCEPTS_PER_ITEM = 200
MAX_POOLED_EXCERPTS = 40

logger = logging.getLogger("conceptintel.content_generation.jobs")


def _set_stage(db, job: ContentGenerationJob, stage: str, status: Optional[str] = None) -> None:
    """Writes the human-readable progress stage (and optionally status) and commits so pollers see it."""
    job.stage = stage
    if status:
        job.status = status
    db.commit()


def _fail(db, job: ContentGenerationJob, message: str) -> None:
    """Marks the job Failed with a truncated reason and notifies the teacher (notification errors are swallowed)."""
    job.status = "Failed"
    job.stage = None
    job.error_message = message[:2000]
    job.completed_at = datetime.utcnow()
    db.commit()
    try:
        create_notification(
            db, job.teacher_id, NotificationType.CONTENT_GENERATION_FAILED,
            title="Content generation failed",
            message=f"{job.concept_name or 'Your content'} could not be generated: {message[:160]}",
            link=f"/content-studio?course={job.course_id}",
        )
        db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not notify teacher %s of generation failure: %s", job.teacher_id, e)


def run_generation_job(job_id: int) -> None:
    """Entry point handed to BackgroundTasks. Never raises."""
    db = SessionLocal()
    try:
        job = db.query(ContentGenerationJob).filter(ContentGenerationJob.id == job_id).first()
        if not job:
            logger.warning("Generation job %s vanished before it ran", job_id)
            return

        try:
            req: Dict[str, Any] = json.loads(job.request_json or "{}")
        except (json.JSONDecodeError, TypeError):
            _fail(db, job, "The saved request for this job is unreadable.")
            return

        course = db.query(Course).filter(Course.id == job.course_id).first()
        if not course or not course.catalog_id:
            _fail(db, job, "This course no longer has a catalog entry / concept graph.")
            return

        _set_stage(db, job, "Looking up the concept", status="Running")

        # Resolved here rather than trusting what the client sent, and re-resolved at
        # run time rather than at enqueue time - the graph can change while a job sits
        # in the queue.
        graph = neo4j_service.get_catalog_graph(course.catalog_id)
        node = next((n for n in graph.get("nodes", []) if n.get("id") == req.get("concept_node_id")), None)
        if not node:
            _fail(db, job, "That concept is no longer in this course's concept graph.")
            return

        parents = neo4j_service.get_concept_parents(course.catalog_id, req["concept_node_id"])
        parent = parents[0] if parents else None
        target = (req.get("target") or "concept").lower()

        if target in ("parent", "combined") and not parent:
            _fail(db, job, f"'{node.get('name')}' has no prerequisite concept to use.")
            return

        if target == "parent":
            node_id = parent["id"]
            concept_name = parent["name"]
            description = parent.get("description") or ""
            depth = parent.get("depth")
            parent_name = parent_description = ""
            combine = False
        else:
            node_id = req["concept_node_id"]
            concept_name = node.get("name") or job.concept_name or "this concept"
            description = node.get("description") or ""
            depth = node.get("depth")
            parent_name = parent["name"] if parent else ""
            parent_description = (parent.get("description") or "") if parent else ""
            combine = target == "combined"

        # Several concepts in one item: the item covers them all. Their descriptions are joined, their course material is
        # retrieved for each, and the title names them. (Replaces the prerequisite options, which only apply to one concept.)
        extra_nodes = []
        if req.get("extra_concept_ids") and target == "concept":
            by_id = {n.get("id"): n for n in graph.get("nodes", [])}
            extra_nodes = [by_id[i] for i in dict.fromkeys(req["extra_concept_ids"][:MAX_CONCEPTS_PER_ITEM - 1]) if i in by_id and i != node_id]
            if extra_nodes:
                names = [concept_name] + [n.get("name") or "" for n in extra_nodes]
                # A long list (a whole week or more) gets shorter descriptions so the request stays a sensible size.
                clip = 100000 if len(names) <= 12 else 140
                description = "\n".join(
                    f"{n}: {d[:clip]}" for n, d in zip(names, [description] + [(x.get("description") or "") for x in extra_nodes])
                )
                concept_name = " + ".join(names)
                parent_name = parent_description = ""
                combine = False

        # ── grounding ──
        # A teacher-supplied document wins outright: they picked it for THIS request,
        # so retrieving the course's own material as well would only dilute it.
        source_text = (req.get("source_text") or "").strip()
        excerpts = ""
        excerpt_count = 0
        if source_text:
            _set_stage(db, job, "Reading the document you supplied")
        else:
            # Always grounded: no supplied document means there must be course material to draw on.
            if not req.get("use_course_material", True):
                _fail(db, job, USE_MATERIAL_REQUIRED_MESSAGE)
                return
            _set_stage(db, job, "Finding relevant course material")
            try:
                if extra_nodes:  # the joined text matches nothing well, so ask for each concept in turn and pool the excerpts
                    per_concept, seen_chunks = [], set()
                    for n in [node] + extra_nodes:
                        try:
                            got = retrieve_or_raise(db, job.course_id, n.get("name") or "", n.get("description") or "")
                        except GroundingError:
                            continue
                        mine = []
                        for h in got:
                            if h.get("chunk_id") not in seen_chunks:
                                seen_chunks.add(h.get("chunk_id"))
                                mine.append(h)
                        per_concept.append(mine)
                    # Take the best excerpts of each concept in turn, so a long list of concepts cannot swamp the request.
                    hits = []
                    for rank in range(max((len(m) for m in per_concept), default=0)):
                        for m in per_concept:
                            if rank < len(m) and len(hits) < MAX_POOLED_EXCERPTS:
                                hits.append(m[rank])
                    if not hits:
                        raise GroundingError("None of the course material matched these concepts yet.", 422)
                else:
                    hits = retrieve_or_raise(db, job.course_id, concept_name, description)
            except GroundingError as e:
                _fail(db, job, e.message)
                return
            if combine and parent_name:
                try:
                    seen = {h.get("chunk_id") for h in hits}
                    for h in retrieve_for_concept(db, job.course_id, parent_name, parent_description):
                        if h.get("chunk_id") not in seen:
                            hits.append(h)
                            seen.add(h.get("chunk_id"))
                except Exception as e:  # noqa: BLE001 - the prerequisite's excerpts are extra
                    logger.warning("Prerequisite retrieval failed for '%s': %s", parent_name, e)
            excerpts = format_excerpts(hits)
            excerpt_count = len(hits)

        course_outline = ""
        try:
            course_outline = get_course_outline_text(db, job.course_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not load the course outline for course %s: %s", job.course_id, e)

        # ── generation ──
        content_type = job.content_type
        owner = db.query(User).filter(User.id == job.teacher_id).first()
        is_student = bool(owner and (owner.role or "").lower() == "student")  # a student's own practice set: private to them
        count = int(req.get("card_count") or req.get("question_count") or 5)
        subject = f"{parent_name} + {concept_name}" if combine and parent_name else concept_name
        if len(subject) > 90:
            subject = f"{concept_name.split(' + ')[0]} and {len(extra_nodes)} more concepts"

        # The single CLO the teacher explicitly picked for THIS item (see routes.py's
        # sync path) - fetched once here so flashcards/MCQ/study-guide generation can
        # actually target it, not just record it on the row after the fact.
        target_clo = None
        clo_id = req.get("clo_id")
        if clo_id:
            clo_row = db.query(CLO).filter(CLO.id == clo_id, CLO.catalog_id == course.catalog_id).first()
            if clo_row:
                target_clo = {"code": clo_row.code, "title": clo_row.title, "description": clo_row.description or ""}

        shared = dict(
            difficulty=job.difficulty,
            rag_context=excerpts,
            parent_concept=parent_name,
            parent_description=parent_description,
            combine_with_parent=combine,
            course_outline=course_outline,
            language=req.get("language") or "English",
            source_text=source_text,
        )

        # After retrieval (which used the plain description): tell the generator how deep the course goes.
        description = description + (f"\n\n{_depth_instruction(depth)}" if _depth_instruction(depth) else "")
        try:
            if content_type == "flashcard":
                _set_stage(db, job, f"Writing {count} flashcards")
                result = generation_service.generate_flashcards(concept_name, description, count, clo=target_clo, **shared)
                title = f"Flashcards: {subject}"
            elif content_type in ("mcq", "quiz"):
                import_existing = bool(req.get("import_existing")) and bool(source_text)
                _set_stage(
                    db, job,
                    "Reading the questions in your document" if import_existing
                    else f"Writing {count} questions",
                )
                # Style and import are question-only, so they go here rather than into
                # `shared` - the flashcard and study-guide generators take neither.
                result = generation_service.generate_mcq(
                    concept_name, description, count,
                    question_styles=req.get("question_styles") or [],
                    import_existing=import_existing,
                    clo=target_clo,
                    **shared,
                )
                title = f"{'Quiz' if content_type == 'quiz' else 'Practice MCQs'}: {subject}"
            elif content_type == "assignment":
                _set_stage(db, job, "Drafting the assignment brief and rubric")
                clos = [
                    {"code": c.code, "title": c.title}
                    for c in db.query(CLO).filter(CLO.catalog_id == course.catalog_id).order_by(CLO.code.asc()).all()
                ]
                wanted = [i for i in [req.get("clo_id"), *(req.get("extra_clo_ids") or [])] if i]
                focus = [
                    f"{c.code} - {c.title}"
                    for c in db.query(CLO).filter(CLO.catalog_id == course.catalog_id, CLO.id.in_(wanted)).order_by(CLO.code.asc()).all()
                ] if wanted else []
                result = generation_service.generate_assignment(
                    concept_name, description, clos=clos, criteria_count=req.get("criteria_count"), focus_clos=focus, **shared
                )
                title = f"Assignment: {subject}"
            elif content_type == "slides":
                _set_stage(db, job, "Building the slides")
                result = generation_service.generate_slides(
                    concept_name, description, int(req.get("slide_count") or 8), clo=target_clo, **shared
                )
                title = f"Slides: {subject}"
            else:
                _set_stage(db, job, "Writing the study guide")
                result = generation_service.generate_study_guide(concept_name, description, clo=target_clo, **shared)
                title = f"Study Guide: {subject}"
            if content_type in ("assignment", "quiz") and not is_student:
                _set_stage(db, job, "Applying the rubric")
                result = rubric_service.apply(
                    db, job.teacher_id, content_type, req.get("rubric_template_id"), result, concept_name,
                    target_clo["code"] if target_clo else None,
                )
        except RuntimeError as e:
            _fail(db, job, str(e))
            return

        _set_stage(db, job, "Saving")
        item = GeneratedContent(
            course_id=job.course_id, catalog_id=course.catalog_id,
            concept_node_id=node_id, concept_name=concept_name,
            content_type=content_type, title=title,
            payload_json=json.dumps(result),
            difficulty=job.difficulty,
            # A supplied document counts as one grounding source; without this the
            # library would badge a document-grounded set as "Ungrounded".
            grounded_excerpts=excerpt_count or (1 if source_text else 0),
            language=shared["language"],
            clo_id=req.get("clo_id"),
            created_by_teacher_id=job.teacher_id,
            status="Private" if is_student else "PendingReview",
        )
        db.add(item)
        db.flush()

        job.status = "Completed"
        job.stage = None
        job.result_content_id = item.id
        job.completed_at = datetime.utcnow()
        db.commit()

        try:
            create_notification(
                db, job.teacher_id, NotificationType.CONTENT_GENERATION_READY,
                title="Your practice set is ready" if is_student else "Your content is ready",
                message=(f'"{title}" is ready. Only you can see it.' if is_student
                         else f'"{title}" has been generated and is waiting for your review.'),
                link=(f"/content-studio?course={job.course_id}&tab=study" if is_student else f"/content/{job.course_id}/{item.id}"),
            )
            db.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning("Generated content %s but could not notify: %s", item.id, e)

    except Exception as e:  # noqa: BLE001 - a background task must never die silently
        logger.exception("Generation job %s crashed", job_id)
        try:
            db.rollback()
            job = db.query(ContentGenerationJob).filter(ContentGenerationJob.id == job_id).first()
            if job and job.status not in ("Completed", "Failed"):
                _fail(db, job, f"{type(e).__name__}: {e}")
        except Exception:  # noqa: BLE001
            logger.exception("Could not even mark job %s as failed", job_id)
    finally:
        db.close()
