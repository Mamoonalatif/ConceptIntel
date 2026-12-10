"""Manual edit-proposal approval workflow (mounted under /graph) - single node/relationship edits
made in the Concept Graph UI need course coordinator sign-off before they reach Neo4j:
  GET  /graph/edit-proposals/pending                - manual edits awaiting coordinator approval (scoped)
  POST /graph/edit-proposals/{proposal_id}/approve  - coordinator approves; the edit is written to Neo4j
  POST /graph/edit-proposals/{proposal_id}/reject   - coordinator rejects; nothing reaches Neo4j
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import Course, User, GraphEditProposal
from app.knowledge_graph.schemas import EditProposalResponse
from app.auth.routes import get_current_course_coordinator, CourseScope
from app.knowledge_graph import revision_service
from app.content_processing.schemas import CoordinatorDecisionRequest

router = APIRouter()


def _assert_edit_proposal_in_scope(db: Session, proposal_id: int, scope: CourseScope) -> None:
    """See _assert_revision_in_scope - same check for manual edit proposals."""
    if scope.catalog_ids is None:
        return
    proposal = db.query(GraphEditProposal).filter(GraphEditProposal.id == proposal_id).first()
    if not proposal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Edit proposal not found")
    if proposal.catalog_id not in scope.catalog_ids:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not the assigned Course Coordinator for this proposal's subject.",
        )



# ─────────────────────────────────────────────
#  MANUAL EDIT APPROVAL WORKFLOW
#  (single node/relationship edits made directly in the Concept Graph UI -
#  every one of these needs course coordinator sign-off before it reaches Neo4j,
#  same as the AI-pipeline revisions above)
# ─────────────────────────────────────────────

# UI→API: CourseCoordinatorDashboard.tsx · fetchPendingEditProposals() → graphService.listPendingEditProposals
@router.get("/edit-proposals/pending")
def list_pending_edit_proposals(
    db: Session = Depends(get_db),
    scope: CourseScope = Depends(get_current_course_coordinator)
):
    """Every manual graph edit currently awaiting coordinator approval, scoped to
    the catalog subjects this coordinator is assigned to. Each entry is enriched
    with course/teacher names for the UI."""
    proposals = (
        db.query(GraphEditProposal)
        .filter(GraphEditProposal.status == "Pending")
        .order_by(GraphEditProposal.created_at.asc())
        .all()
    )
    results = []
    for proposal in proposals:
        if scope.catalog_ids is not None and proposal.catalog_id not in scope.catalog_ids:
            continue
        course = db.query(Course).filter(Course.id == proposal.course_id).first()
        teacher = db.query(User).filter(User.id == proposal.teacher_id).first()
        entry = revision_service.serialize_edit_proposal(proposal)
        entry["course_name"] = course.name if course else f"Course #{proposal.course_id}"
        entry["course_code"] = course.code if course else None
        entry["teacher_name"] = teacher.full_name if teacher else "Unknown"
        results.append(entry)
    return results


# UI→API: CourseCoordinatorDashboard.tsx · "Reject" button (handleEditProposalDecision) → graphService.approveEditProposal
@router.post("/edit-proposals/{proposal_id}/approve", response_model=EditProposalResponse)
def approve_edit_proposal(
    proposal_id: int,
    decision: CoordinatorDecisionRequest,
    db: Session = Depends(get_db),
    scope: CourseScope = Depends(get_current_course_coordinator)
):
    """Course Coordinator approves a pending manual edit - this is the point where
    it actually gets written into Neo4j."""
    _assert_edit_proposal_in_scope(db, proposal_id, scope)
    proposal = revision_service.decide_edit_proposal(
        db, proposal_id, approve=True, coordinator_id=scope.user.id, notes=decision.notes
    )
    return revision_service.serialize_edit_proposal(proposal)


# UI→API: CourseCoordinatorDashboard.tsx · "Reject" button (handleEditProposalDecision) → graphService.rejectEditProposal
@router.post("/edit-proposals/{proposal_id}/reject", response_model=EditProposalResponse)
def reject_edit_proposal(
    proposal_id: int,
    decision: CoordinatorDecisionRequest,
    db: Session = Depends(get_db),
    scope: CourseScope = Depends(get_current_course_coordinator)
):
    """Course Coordinator rejects a pending manual edit - it never reaches Neo4j."""
    _assert_edit_proposal_in_scope(db, proposal_id, scope)
    proposal = revision_service.decide_edit_proposal(
        db, proposal_id, approve=False, coordinator_id=scope.user.id, notes=decision.notes
    )
    return revision_service.serialize_edit_proposal(proposal)
