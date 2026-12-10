"""Student hand-ins and the teacher's submission listing/download.

Endpoints (all under the /courses prefix):
- POST /{course_id}/assignments/{assignment_id}/submit                                   - student submits a file or typed text
- GET  /{course_id}/assignments/{assignment_id}/submissions                              - teacher lists all submissions (real grades)
- GET  /{course_id}/assignments/{assignment_id}/submissions/{submission_id}/download     - teacher downloads a submitted file
"""
import threading
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404, assert_course_access
from app.database.connection import get_db
from app.database.models import Assignment, AssignmentSubmission, User
from app.assignments.schemas import SubmissionSummary, SubmissionResponse
from app.auth.routes import get_current_teacher, get_current_student
from app.upload.services import store_file, download_stored_file, delete_stored_file
from app.notifications.service import create_notification
from app.notifications.types import NotificationType
from app.assignments import similarity_service
from app.assignments.routes._common import (
    MAX_TEXT_SUBMISSION_CHARS, _read_and_validate_upload, _is_past_due, _get_owned_assignment,
    _reset_grade_fields, _file_download_response,
)
from app.assignments.routes._serializers import _student_facing_submission, _submission_to_response

router = APIRouter()


# UI→API: Assignments.tsx · handleSubmit() → assignmentService.submit
@router.post("/{course_id}/assignments/{assignment_id}/submit", response_model=SubmissionSummary, status_code=status.HTTP_201_CREATED)
def submit_assignment(
    course_id: int,
    assignment_id: int,
    file: Optional[UploadFile] = File(None),
    text: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_student: User = Depends(get_current_student),
):
    """Student hands in work EITHER as an uploaded file OR as typed text (send exactly one).
    Resubmitting replaces the previous work, allowed until the deadline and until the
    teacher returns a grade (a reopened assignment - see reassign - allows it again).
    The first hand-in after the deadline is accepted but flagged late. Resubmitting
    clears any pending AI draft so the new work is graded afresh."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_student)

    assignment = db.query(Assignment).filter(Assignment.id == assignment_id, Assignment.course_id == course_id).first()
    if not assignment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assignment not found")

    has_file = file is not None and bool(file.filename)
    typed = (text or "").strip()
    if has_file and typed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Submit either a file or typed text, not both.")
    if not has_file and not typed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Attach a file or type your answer before submitting.")
    if typed and len(typed) > MAX_TEXT_SUBMISSION_CHARS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Typed answers are limited to {MAX_TEXT_SUBMISSION_CHARS} characters.")

    existing = (
        db.query(AssignmentSubmission)
        .filter(AssignmentSubmission.assignment_id == assignment_id, AssignmentSubmission.student_id == current_student.id)
        .first()
    )
    is_past_due = _is_past_due(assignment)
    if existing and existing.grade_status == "Approved":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This work has already been graded and returned.")
    if existing and is_past_due:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The deadline has passed, so you can no longer change your submission.")

    file_url = file_filename = None
    if has_file:
        content, extension, file_filename = _read_and_validate_upload(file)
        file_url = store_file(content, file_filename, extension, f"assignment_submissions/{assignment_id}/{current_student.id}")

    if existing:
        if existing.file_url:
            try:
                delete_stored_file(existing.file_url)
            except Exception as e:
                print(f"Warning: failed to delete previous submission file: {str(e)}")
        submission = existing
    else:
        submission = AssignmentSubmission(assignment_id=assignment_id, student_id=current_student.id)
        db.add(submission)

    submission.file_url = file_url
    submission.file_filename = file_filename
    submission.text_body = typed or None
    submission.submitted_at = datetime.utcnow()
    submission.is_late = is_past_due
    # New work invalidates the cached text, old similarity report and any ungraded AI draft.
    submission.extracted_text = None
    submission.similarity_json = None
    _reset_grade_fields(submission)
    submission.grade_status = "Ungraded"
    db.commit()
    db.refresh(submission)
    # Similar-assignment check runs in the background (text extraction can be slow)
    # so the student's hand-in returns immediately; the teacher sees the result later.
    threading.Thread(target=similarity_service.refresh_similarity_background, args=(assignment_id,), daemon=True).start()

    try:
        create_notification(
            db, assignment.teacher_id, NotificationType.ASSIGNMENT_SUBMITTED,
            title="Assignment submitted",
            message=f"{current_student.full_name} submitted '{assignment.title}' in {course.name}.",
            link=f"/course/{course_id}",
        )
    except Exception as e:
        print(f"Warning: failed to notify teacher of submission: {str(e)}")

    return _student_facing_submission(submission)


# UI→API: Assignments.tsx · refreshTeacherView() → assignmentService.listSubmissions
@router.get("/{course_id}/assignments/{assignment_id}/submissions", response_model=List[SubmissionResponse])
def list_submissions(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher lists every submission with real grade/feedback (no review-gate hiding)."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    # Teachers see everything regardless of grade_status - they're the reviewer,
    # not the audience the review gate exists for. Only _student_facing_submission
    # (used in _to_response's my_submission) nulls grade/feedback pre-approval.
    return [_submission_to_response(s) for s in assignment.submissions]


# UI→API: Assignments.tsx · handleSubmit() → assignmentService.downloadSubmissionUrl
@router.get("/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/download")
def download_submission(
    course_id: int,
    assignment_id: int,
    submission_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher downloads a student's submitted file."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    submission = next((s for s in assignment.submissions if s.id == submission_id), None)
    if not submission:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")

    if not submission.file_url:  # typed answer: serve it as a text file
        return Response(
            content=(submission.text_body or "").encode("utf-8"), media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="typed-answer.txt"'},
        )
    return _file_download_response(download_stored_file(submission.file_url), submission.file_filename)
