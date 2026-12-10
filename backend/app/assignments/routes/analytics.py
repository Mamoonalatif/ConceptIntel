"""Teacher-side analytics over an assignment's submissions.

Endpoints (all under the /courses prefix):
- POST /{course_id}/assignments/{assignment_id}/similarity/check - re-run the similar-assignment check now
- GET  /{course_id}/assignments/{assignment_id}/misconceptions   - class-wide misconceptions grouped by concept
"""
from typing import List

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import User
from app.assignments.schemas import SubmissionResponse, MisconceptionGroupOut
from app.auth.routes import get_current_teacher
from app.assignments import similarity_service
from app.assignments.routes._common import _get_owned_assignment
from app.assignments.routes._serializers import _submission_to_response, _submission_misconceptions

router = APIRouter()


# UI→API: Assignments.tsx · "SimilarityId" button (handleCheckSimilarity) → assignmentService.checkSimilarity
@router.post("/{course_id}/assignments/{assignment_id}/similarity/check", response_model=List[SubmissionResponse])
def check_similarity(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher re-runs the similar-assignment check for every submission of this
    assignment right now and gets the refreshed submissions back."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    similarity_service.refresh_similarity(db, assignment.id)
    db.refresh(assignment)
    return [_submission_to_response(s) for s in assignment.submissions]


# UI→API: Assignments.tsx · "Expanded" button (toggleSubmissions) → assignmentService.listMisconceptions
@router.get("/{course_id}/assignments/{assignment_id}/misconceptions", response_model=List[MisconceptionGroupOut])
def list_misconceptions(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Class-wide view of the misconceptions the AI found, grouped by concept and
    sorted by how many students share them - the most widespread gaps come first."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    groups: dict = {}
    for s in assignment.submissions:
        for m in (_submission_misconceptions(s) or []):
            key = (m.get("concept_name") or "General").strip() or "General"
            g = groups.setdefault(key, {"concept_name": key, "count": 0, "examples": []})
            g["count"] += 1
            g["examples"].append({
                "student_name": s.student.full_name if s.student else None,
                "misconception": m.get("misconception"), "correction": m.get("correction"),
            })
    return sorted(groups.values(), key=lambda g: -g["count"])
