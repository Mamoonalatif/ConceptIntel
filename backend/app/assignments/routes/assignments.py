"""Assignment CRUD, attachments, reassignment and the class roster.

Endpoints (all under the /courses prefix):
- GET    /{course_id}/assignments                                  - list a course's assignments, shaped per role
- POST   /{course_id}/assignments                                  - teacher posts an assignment (optional attachment)
- PATCH  /{course_id}/assignments/{assignment_id}                  - teacher edits an assignment
- POST   /{course_id}/assignments/{assignment_id}/attachment       - teacher attaches/swaps the reference file
- POST   /{course_id}/assignments/{assignment_id}/reassign         - new deadline + reopen chosen students' work
- GET    /{course_id}/assignments/{assignment_id}/roster           - every student's standing on the assignment
- DELETE /{course_id}/assignments/{assignment_id}                  - delete assignment and its stored files
- GET    /{course_id}/assignments/{assignment_id}/download         - download the assignment's attachment
"""
import threading
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, status
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404, assert_course_access
from app.database.connection import get_db
from app.database.models import Assignment, User
from app.assignments.schemas import AssignmentResponse, AssignmentUpdate, ReassignRequest, RosterEntry
from app.auth.routes import get_current_user, get_current_teacher
from app.upload.services import store_file, download_stored_file, delete_stored_file
from app.notifications.service import notify_course_students
from app.notifications.types import NotificationType
from app.assignments.routes._common import (
    _read_and_validate_upload, _is_past_due, _active_student_ids, _get_owned_assignment, _file_download_response, _reset_grade_fields,
)
from app.assignments.routes._serializers import _to_response, _submission_status, _submission_to_response

router = APIRouter()


# UI→API: Assignments.tsx · fetchItems() → assignmentService.list
@router.get("/{course_id}/assignments", response_model=List[AssignmentResponse])
def list_assignments(
    course_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """All assignments in a course (soonest due first), shaped for the requesting user's role."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)
    is_oversight = current_user.role.lower() in ("admin", "program_coordinator", "course_coordinator")

    assignments = (
        db.query(Assignment)
        .filter(Assignment.course_id == course_id)
        .order_by(Assignment.due_date.is_(None), Assignment.due_date.asc(), Assignment.created_at.desc())
        .all()
    )
    return [_to_response(a, current_user, is_oversight, db) for a in assignments]


# UI→API: Assignments.tsx · "Post Assignment" button (handleCreateNew) → assignmentService.create
@router.post("/{course_id}/assignments", response_model=AssignmentResponse, status_code=status.HTTP_201_CREATED)
def create_assignment(
    course_id: int,
    title: str = Form(...),
    description: Optional[str] = Form(None),
    due_date: Optional[datetime] = Form(None),
    points: Optional[int] = Form(None),
    concept_node_id: Optional[str] = Form(None),
    concept_name: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher posts an assignment (optional attachment); the student notification is sent in the background."""
    course = _get_course_or_404(db, course_id)
    if course.teacher_id != current_teacher.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not the instructor of this course.")

    attachment_url = None
    attachment_filename = None
    if file is not None and file.filename:
        content, extension, safe_filename = _read_and_validate_upload(file)
        attachment_url = store_file(content, safe_filename, extension, f"assignments/{course_id}")
        attachment_filename = safe_filename

    assignment = Assignment(
        course_id=course_id, teacher_id=current_teacher.id, title=title, description=description,
        due_date=due_date, points=points, attachment_url=attachment_url, attachment_filename=attachment_filename,
        concept_node_id=concept_node_id or None, concept_name=concept_name or None,
    )
    db.add(assignment)
    db.commit()
    db.refresh(assignment)

    # AI-writes the notification summary, then fans it out to every enrolled
    # student - both best-effort (never blocks a successful post) and, more
    # importantly, both SLOW: generate_posting_summary is a real LLM call that
    # can easily take a second or more. This used to run inline, right here,
    # before the response was returned - so clicking "Post Assignment" sat
    # waiting on an AI call it never even saw the result of. Backgrounded now
    # (same pattern as the Supabase-link fix in auth/routes.py): the teacher's
    # button returns the instant the assignment is saved, and the notification
    # lands a moment later.
    # Looked up on the package at call time (not imported by name) so tests can
    # monkeypatch app.assignments.routes._notify_assignment_posted_background.
    from app.assignments import routes as _routes_pkg
    threading.Thread(target=_routes_pkg._notify_assignment_posted_background, args=(course_id, assignment.id), daemon=True).start()

    return _to_response(assignment, current_teacher, is_oversight=True, db=db)


# UI→API: Assignments.tsx · "Save" button (saveEdit) → assignmentService.update
@router.patch("/{course_id}/assignments/{assignment_id}", response_model=AssignmentResponse)
def update_assignment(
    course_id: int,
    assignment_id: int,
    payload: AssignmentUpdate,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher edits title/description/due date/points (only fields sent)."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    if payload.title is not None:
        assignment.title = payload.title
    if payload.description is not None:
        assignment.description = payload.description
    if payload.due_date is not None:
        assignment.due_date = payload.due_date
    elif payload.clear_due_date:
        assignment.due_date = None
    if payload.points is not None:
        assignment.points = payload.points
    if payload.concept_node_id is not None:
        # An empty string unlinks the concept.
        assignment.concept_node_id = payload.concept_node_id or None
        assignment.concept_name = (payload.concept_name or None) if payload.concept_node_id else None
    assignment.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(assignment)
    return _to_response(assignment, current_teacher, is_oversight=True, db=db)


# UI→API: Assignments.tsx · handleReplaceAttachment() → assignmentService.replaceAttachment
@router.post("/{course_id}/assignments/{assignment_id}/attachment", response_model=AssignmentResponse)
def replace_assignment_attachment(
    course_id: int,
    assignment_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher attaches (or swaps) the assignment's reference file after posting."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    content, extension, safe_filename = _read_and_validate_upload(file)
    new_url = store_file(content, safe_filename, extension, f"assignments/{course_id}")
    if assignment.attachment_url:
        try:
            delete_stored_file(assignment.attachment_url)
        except Exception as e:
            print(f"Warning: failed to delete old assignment attachment: {str(e)}")
    assignment.attachment_url = new_url
    assignment.attachment_filename = safe_filename
    assignment.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(assignment)
    return _to_response(assignment, current_teacher, is_oversight=True, db=db)


# UI→API: Assignments.tsx · "Saving" button (handleReassign) → assignmentService.reassign
@router.post("/{course_id}/assignments/{assignment_id}/reassign", response_model=AssignmentResponse)
def reassign_assignment(
    course_id: int,
    assignment_id: int,
    payload: ReassignRequest,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher reassigns: sets a new deadline and, for the students named in
    reopen_student_ids, takes their returned work back to "Ungraded" so they can
    revise and resubmit before the new deadline. Mastery evidence from an earlier
    approval is kept (it was a true record at the time); a later approval adds new
    evidence rather than replacing it. Students are notified."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    assignment.due_date = payload.due_date
    assignment.updated_at = datetime.utcnow()

    reopen = set(payload.reopen_student_ids)
    for s in assignment.submissions:
        if s.student_id in reopen:
            _reset_grade_fields(s)
            s.misconceptions_json = None
            s.grade_status = "Ungraded"
            # Back inside the new window, so it is no longer late unless the date is already past.
            s.is_late = _is_past_due(assignment)
    db.commit()
    db.refresh(assignment)

    try:
        due_str = payload.due_date.strftime('%b %d, %Y %I:%M %p')
        notify_course_students(
            db, course_id, NotificationType.ASSIGNMENT_POSTED,
            title=f"Reassigned: {assignment.title}",
            message=f"New deadline {due_str} in {course.name}.",
            link=f"/course/{course_id}",
        )
    except Exception as e:
        print(f"Warning: failed to notify students of reassignment: {str(e)}")
    return _to_response(assignment, current_teacher, is_oversight=True, db=db)


# UI→API: Assignments.tsx · "Save" button (saveGradeOverride) → assignmentService.roster
# UI→API: Assignments.tsx · handleApprove() → assignmentService.roster
# UI→API: Assignments.tsx · refreshTeacherView() → assignmentService.roster
@router.get("/{course_id}/assignments/{assignment_id}/roster", response_model=List[RosterEntry])
def assignment_roster(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Every enrolled student with their standing on this assignment (Assigned / Missing /
    Submitted / Late / Graded) - the teacher's who-turned-it-in board. Students who
    submitted and then dropped still appear, so no work is hidden."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    by_student = {s.student_id: s for s in assignment.submissions}
    ids = set(_active_student_ids(db, course_id)) | set(by_student)
    users = {u.id: u for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
    entries = []
    for sid in ids:
        u = users.get(sid)
        sub = by_student.get(sid)
        entries.append(RosterEntry(
            student_id=sid, student_name=u.full_name if u else None, student_email=u.email if u else None,
            status=_submission_status(sub, assignment),
            submission=_submission_to_response(sub) if sub else None,
        ))
    entries.sort(key=lambda e: (e.student_name or "").lower())
    return entries


# UI→API: Assignments.tsx · "Edit" button (handleDelete) → assignmentService.remove
@router.delete("/{course_id}/assignments/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_assignment(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Delete an assignment, removing its stored attachment and submission files (best effort)."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    if assignment.attachment_url:
        try:
            delete_stored_file(assignment.attachment_url)
        except Exception as e:
            print(f"Warning: failed to delete assignment attachment: {str(e)}")
    for sub in assignment.submissions:
        if not sub.file_url:
            continue  # typed answer: nothing stored
        try:
            delete_stored_file(sub.file_url)
        except Exception as e:
            print(f"Warning: failed to delete submission file: {str(e)}")
    db.delete(assignment)
    db.commit()
    return None


# UI→API: Assignments.tsx · handleSubmit() → assignmentService.downloadAttachmentUrl
@router.get("/{course_id}/assignments/{assignment_id}/download")
def download_assignment_attachment(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Stream the assignment's attachment to anyone with course access."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)
    assignment = db.query(Assignment).filter(Assignment.id == assignment_id, Assignment.course_id == course_id).first()
    if not assignment or not assignment.attachment_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No attachment for this assignment")

    return _file_download_response(download_stored_file(assignment.attachment_url), assignment.attachment_filename)
