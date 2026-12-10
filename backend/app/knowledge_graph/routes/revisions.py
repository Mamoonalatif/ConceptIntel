"""Graph revision review workflow (mounted under /graph; revisions come from
app/content_processing/pipeline_service.py):
  GET  /graph/revisions/pending               - revisions awaiting coordinator approval (scoped to the coordinator)
  GET  /graph/my-submissions                  - the teacher's own revisions and edit proposals with decisions
  GET  /graph/revisions/{revision_id}         - view one revision (diff + status), access-scoped
  POST /graph/revisions/{revision_id}/approve - coordinator approves; the diff is merged into Neo4j
  POST /graph/revisions/{revision_id}/reject  - coordinator rejects; nothing reaches Neo4j
/revisions/pending is declared before /revisions/{revision_id} on purpose (declaration-order matching).
"""
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import Course, CourseCatalog, User, GraphRevision, GraphBuildJob, GraphEditProposal
from app.auth.routes import get_current_teacher, get_current_user, get_current_course_coordinator, CourseScope
from app.courses.access import assert_course_access
from app.knowledge_graph import revision_service
from app.content_processing.schemas import GraphRevisionResponse, CoordinatorDecisionRequest
from app.knowledge_graph.routes._common import _resolve_catalog_id

router = APIRouter()


def _assert_revision_in_scope(db: Session, revision_id: int, scope: CourseScope) -> None:
    """A catalog-scoped coordinator may only decide on revisions for catalog
    subjects they're actually assigned to - scope.catalog_ids is None only for an
    admin. Without this, any course coordinator could approve/reject another
    coordinator's subject."""
    if scope.catalog_ids is None:
        return
    revision = db.query(GraphRevision).filter(GraphRevision.id == revision_id).first()
    if not revision:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Revision not found")
    if revision.catalog_id not in scope.catalog_ids:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not the assigned Course Coordinator for this revision's subject.",
        )



# ─────────────────────────────────────────────
#  REVISION REVIEW WORKFLOW
#  (proposals produced by app/content_processing/pipeline_service.py)
# ─────────────────────────────────────────────

# UI→API: CourseCoordinatorDashboard.tsx · fetchPendingRevisions() → graphService.listPendingRevisions
@router.get("/revisions/pending")
def list_pending_revisions(
    db: Session = Depends(get_db),
    scope: CourseScope = Depends(get_current_course_coordinator)
):
    """Every revision currently awaiting coordinator approval, scoped to the
    catalog subjects this coordinator is actually assigned to (scope.catalog_ids
    is None only for an admin - unrestricted). Each entry is enriched with the
    course/catalog name so the UI doesn't need a second round-trip per row."""
    revisions = (
        db.query(GraphRevision)
        .filter(GraphRevision.status == "PendingCoordinatorApproval")
        .order_by(GraphRevision.created_at.asc())
        .all()
    )
    results = []
    for revision in revisions:
        if scope.catalog_ids is not None and revision.catalog_id not in scope.catalog_ids:
            continue
        job = db.query(GraphBuildJob).filter(GraphBuildJob.id == revision.job_id).first()
        course_id = job.course_id if job else None
        catalog = db.query(CourseCatalog).filter(CourseCatalog.id == revision.catalog_id).first()
        submitted_by = db.query(User).filter(User.id == revision.submitted_by_teacher_id).first()
        entry = revision_service.serialize_revision(revision)
        entry["course_name"] = catalog.name if catalog else f"Course #{revision.catalog_id}"
        entry["course_code"] = catalog.code if catalog else None
        entry["course_id"] = course_id
        entry["submitted_by_name"] = submitted_by.full_name if submitted_by else "Unknown"
        results.append(entry)
    return results


# UI→API: GraphSubmissionLog.tsx · formatWhen() → graphService.getMySubmissions
@router.get("/my-submissions")
def list_my_graph_submissions(
    course_id: int = Query(default=None),
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Every graph revision and manual edit this teacher has submitted, with its
    current status and the coordinator's decision/notes - the teacher's side of the
    approval workflow. Declared above /revisions/{revision_id} deliberately: FastAPI
    matches routes in declaration order, so a literal path registered after the
    parameterised one would never be reached.

    Optionally narrowed to one course section via ?course_id=, for the course page.
    Revisions are matched on the catalog subject (not the section) because the graph
    itself is catalog-scoped and a revision's course link lives on its build job."""
    catalog_id = None
    if course_id is not None:
        course = db.query(Course).filter(Course.id == course_id).first()
        if not course:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
        assert_course_access(db, course, current_teacher)
        catalog_id = _resolve_catalog_id(course)

    revision_query = db.query(GraphRevision).filter(
        (GraphRevision.submitted_by_teacher_id == current_teacher.id)
        | (GraphRevision.teacher_reviewed_by_id == current_teacher.id)
    )
    if catalog_id is not None:
        revision_query = revision_query.filter(GraphRevision.catalog_id == catalog_id)
    revisions = revision_query.order_by(GraphRevision.created_at.desc()).all()

    proposal_query = db.query(GraphEditProposal).filter(GraphEditProposal.teacher_id == current_teacher.id)
    if course_id is not None:
        proposal_query = proposal_query.filter(GraphEditProposal.course_id == course_id)
    proposals = proposal_query.order_by(GraphEditProposal.created_at.desc()).all()

    # Resolve every referenced catalog and coordinator in one query each rather than
    # per row, so a teacher with a long history doesn't fan out into N+1 lookups.
    catalog_ids = {r.catalog_id for r in revisions} | {p.catalog_id for p in proposals}
    catalogs = {
        c.id: c for c in db.query(CourseCatalog).filter(CourseCatalog.id.in_(catalog_ids)).all()
    } if catalog_ids else {}
    coordinator_ids = {r.coordinator_id for r in revisions if r.coordinator_id} | {
        p.coordinator_id for p in proposals if p.coordinator_id
    }
    coordinators = {
        u.id: u.full_name for u in db.query(User).filter(User.id.in_(coordinator_ids)).all()
    } if coordinator_ids else {}

    def decorate(entry: dict, catalog_id_value: int, coordinator_id_value):
        catalog = catalogs.get(catalog_id_value)
        entry["subject_name"] = catalog.name if catalog else f"Subject #{catalog_id_value}"
        entry["subject_code"] = catalog.code if catalog else None
        entry["coordinator_name"] = coordinators.get(coordinator_id_value)
        return entry

    return {
        "revisions": [
            decorate(revision_service.serialize_revision(r), r.catalog_id, r.coordinator_id)
            for r in revisions
        ],
        "edit_proposals": [
            decorate(revision_service.serialize_edit_proposal(p), p.catalog_id, p.coordinator_id)
            for p in proposals
        ],
    }


@router.get("/revisions/{revision_id}", response_model=GraphRevisionResponse)
def get_revision(
    revision_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """View a proposed graph revision (diff) and its current review status.

    Scoped, not just authenticated: a revision diff is unreleased curriculum work,
    so only the teacher who submitted it, a teacher who actually teaches a section
    of that catalog subject, or an oversight role (admin/coordinator) may read it.
    Without this any logged-in user - including a student in an unrelated course -
    could page through every revision on the platform by guessing IDs.
    """
    revision = db.query(GraphRevision).filter(GraphRevision.id == revision_id).first()
    if not revision:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Revision not found")

    is_oversight = (
        current_user.role.lower() in ("admin", "program_coordinator", "course_coordinator")
        or current_user.is_program_coordinator
        or current_user.is_course_coordinator
    )
    if not is_oversight and revision.submitted_by_teacher_id != current_user.id:
        teaches_subject = (
            db.query(Course)
            .filter(
                Course.teacher_id == current_user.id,
                Course.catalog_id == revision.catalog_id,
            )
            .first()
        )
        if not teaches_subject:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have access to this revision.",
            )

    return revision_service.serialize_revision(revision)


# UI→API: CourseCoordinatorDashboard.tsx · "Reject" button (handleCoordinatorDecision) → graphService.approveRevision
@router.post("/revisions/{revision_id}/approve", response_model=GraphRevisionResponse)
def approve_revision(
    revision_id: int,
    decision: CoordinatorDecisionRequest,
    db: Session = Depends(get_db),
    scope: CourseScope = Depends(get_current_course_coordinator)
):
    """Course Coordinator gives final approval on a teacher-reviewed revision. This
    is the point where the diff actually gets merged into Neo4j - nothing before
    this step touches the graph database."""
    _assert_revision_in_scope(db, revision_id, scope)
    revision = revision_service.coordinator_decide(
        db, revision_id, approve=True, coordinator_id=scope.user.id, notes=decision.notes
    )
    return revision_service.serialize_revision(revision)


# UI→API: CourseCoordinatorDashboard.tsx · "Reject" button (handleCoordinatorDecision) → graphService.rejectRevision
@router.post("/revisions/{revision_id}/reject", response_model=GraphRevisionResponse)
def reject_revision(
    revision_id: int,
    decision: CoordinatorDecisionRequest,
    db: Session = Depends(get_db),
    scope: CourseScope = Depends(get_current_course_coordinator)
):
    """Course Coordinator rejects a teacher-reviewed revision - it never reaches Neo4j."""
    _assert_revision_in_scope(db, revision_id, scope)
    revision = revision_service.coordinator_decide(
        db, revision_id, approve=False, coordinator_id=scope.user.id, notes=decision.notes
    )
    return revision_service.serialize_revision(revision)
