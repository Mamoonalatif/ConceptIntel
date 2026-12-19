"""Teacher-side analytics over an assignment's submissions.

Endpoints (all under the /courses prefix):
- POST /{course_id}/assignments/{assignment_id}/similarity/check - re-run the similar-assignment check now
- GET  /{course_id}/assignments/{assignment_id}/misconceptions   - class-wide misconceptions grouped by concept
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import User
from app.assignments.schemas import SubmissionResponse, MisconceptionGroupOut
from app.auth.routes import get_current_teacher
import json

from app.assignments import similarity_service, viva_service, web_check_service
from app.assignments.routes._common import _get_owned_assignment, _get_submission_or_404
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


# UI→API: Assignments.tsx · "Check the web" button on one submission
@router.post("/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/web-check", response_model=SubmissionResponse)
def web_check(
    course_id: int, assignment_id: int, submission_id: int,
    db: Session = Depends(get_db), current_teacher: User = Depends(get_current_teacher),
):
    """Searches the web for a few distinctive sentences of this one submission (a handful of free searches)."""
    if not web_check_service.configured():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Web search is not set up. Add SERPER_API_KEY (free at serper.dev) to the backend settings.")
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    sub = _get_submission_or_404(assignment, submission_id)
    text = similarity_service.extract_and_cache_text(db, sub)
    try:
        result = web_check_service.check_text(text, f"{assignment.title}. {assignment.description or ''}")
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))
    report = json.loads(sub.similarity_json) if sub.similarity_json else {"level": "none", "max_score": 0.0, "matches": []}
    report["web"] = result
    sub.similarity_json = json.dumps(report)
    db.commit()
    return _submission_to_response(sub)


class VivaIn(BaseModel):
    questions: Optional[List[dict]] = None
    marks: Optional[float] = None
    max_marks: Optional[float] = None
    notes: Optional[str] = None
    held: Optional[bool] = None
    weight: Optional[float] = None  # % of the final grade the viva counts for (0 = not counted)


# UI→API: Assignments.tsx · "Viva questions" button (one AI call, only on click)
@router.post("/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/viva/questions", response_model=SubmissionResponse)
def viva_questions(
    course_id: int, assignment_id: int, submission_id: int,
    db: Session = Depends(get_db), current_teacher: User = Depends(get_current_teacher),
):
    """Drafts viva questions about this student's own submission for the teacher to ask in person."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    sub = _get_submission_or_404(assignment, submission_id)
    text = similarity_service.extract_and_cache_text(db, sub)
    if len(text.split()) < 30:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This submission has too little text to write viva questions from.")
    try:
        questions = viva_service.generate_questions(assignment.title, assignment.description or "", text)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Could not write viva questions: {e}")
    sub.viva_json = json.dumps(viva_service.merge(viva_service.load(sub.viva_json), questions=questions))
    db.commit()
    return _submission_to_response(sub)


# UI→API: Assignments.tsx · viva panel "Save" (marks, notes, edited questions)
@router.put("/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/viva", response_model=SubmissionResponse)
def save_viva(
    course_id: int, assignment_id: int, submission_id: int, body: VivaIn,
    db: Session = Depends(get_db), current_teacher: User = Depends(get_current_teacher),
):
    """Records the teacher's viva marks, notes and whether the viva has been held. No AI call."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    sub = _get_submission_or_404(assignment, submission_id)
    if body.marks is not None and body.max_marks is not None and body.marks > body.max_marks:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Viva marks cannot be more than the maximum.")
    sub.viva_json = json.dumps(viva_service.merge(
        viva_service.load(sub.viva_json), questions=body.questions, marks=body.marks, max_marks=body.max_marks,
        notes=body.notes, held=body.held, weight=body.weight))
    if sub.grade_status == "Approved":
        viva_service.apply_to_grade(sub)
    db.commit()
    return _submission_to_response(sub)
