# Assignments API: teachers create/edit assignments and rubrics and run the AI-grade ->
# review -> approve workflow; students submit files and see only approved grades.
# Downstream effects (mastery, CLO/PLO attainment, points, notifications) run on approval.
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, status
from fastapi.responses import Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database.connection import get_db, SessionLocal
import json
from app.database.models import (
    Assignment, AssignmentSubmission, Course, User, Rubric, RubricCriterion, RubricLevel,
    CLO, CLOAttainment, CLOAttainmentEvidence, Enrollment,
)
from app.assignments.schemas import (
    AssignmentResponse, AssignmentUpdate, SubmissionSummary, SubmissionResponse, ManualGradeUpdate,
    ReassignRequest, RosterEntry,
    RubricSaveRequest, RubricOut, RubricCriterionOut, RubricLevelOut, GradeApproveRequest, MisconceptionGroupOut,
)
from app.auth.routes import get_current_user, get_current_teacher, get_current_student
from app.courses.access import assert_course_access
from app.upload.services import store_file, download_stored_file, delete_stored_file, get_content_type
from app.notifications.service import create_notification, notify_course_students
from app.notifications.types import NotificationType
from app.notifications.ai_summary import generate_posting_summary
from app.assignments import grading_service, rubric_service, similarity_service
from app.knowledge_graph.services import neo4j_service, build_node_id
from app.mastery import service as mastery_service
from app.gamification import service as gamification_service
from app.outcomes import services as outcomes_service

router = APIRouter(prefix="/courses", tags=["Assignments"])

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".txt", ".zip", ".jpg", ".jpeg", ".png"}
MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB
MAX_TEXT_SUBMISSION_CHARS = 50_000  # typed answers; ~10k words is plenty for any assignment
# How long a grading lock is honored before being treated as abandoned (e.g. the
# process crashed mid-grade) rather than wedging the submission un-gradeable
# forever. Generous relative to grading_service's own worst case (3 attempts x
# 60s timeout each).
GRADING_LOCK_TIMEOUT_SECONDS = 200
# Tolerance for "does this rubric's criteria sum to the assignment's points" -
# floats accumulate small rounding error even when nothing is actually wrong.
RUBRIC_SUM_TOLERANCE = 0.5


def _get_course_or_404(db: Session, course_id: int) -> Course:
    """Fetch the course by id or raise a 404."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    return course


def _notify_assignment_posted_background(course_id: int, assignment_id: int) -> None:
    """Runs off the request thread - see the call site in create_assignment for
    why (an inline LLM call there made every "Post Assignment" click wait on it).

    Split into two short-lived DB sessions around the LLM call rather than one
    long-lived one held open across it: generate_posting_summary can take up to
    60 seconds (3 retries), and a pooled connection checked out for that whole
    window - multiplied by however many teachers post something around the same
    time - is exactly the kind of thing that starves the pool for every OTHER
    request the app is serving, unrelated ones included. Fetching first, closing,
    then reopening only to write keeps each checkout down to milliseconds."""
    bg_db = SessionLocal()
    try:
        course = bg_db.query(Course).filter(Course.id == course_id).first()
        assignment = bg_db.query(Assignment).filter(Assignment.id == assignment_id).first()
        if not course or not assignment:
            return
        due_str = f" Due {assignment.due_date.strftime('%b %d, %Y %I:%M %p')}." if assignment.due_date else ""
        points_str = f" Worth {assignment.points} points." if assignment.points else ""
        content = f"Posted in {course.name}.{due_str}{points_str} {assignment.description or ''}".strip()
        title = assignment.title
    finally:
        bg_db.close()

    try:
        summary = generate_posting_summary("assignment", title, content)
        bg_db = SessionLocal()
        try:
            notify_course_students(
                bg_db, course_id, NotificationType.ASSIGNMENT_POSTED,
                title=f"New assignment: {title}",
                message=summary,
                link=f"/course/{course_id}",
            )
        finally:
            bg_db.close()
    except Exception as e:
        print(f"Warning: failed to create assignment notifications: {str(e)}")


def _read_and_validate_upload(file: UploadFile) -> tuple[bytes, str, str]:
    """Check the file extension and 25MB limit; return (bytes, extension, safe filename)."""
    extension = Path(file.filename).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type. Supported formats: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )
    content = file.file.read()
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File exceeds the 25MB size limit.")
    return content, extension, Path(file.filename).name


def _student_facing_submission(sub: AssignmentSubmission) -> SubmissionSummary:
    """A student's own view of their submission - grade/feedback are nulled out
    unless a teacher has actually approved the grade (grade_status="Approved").
    Without this, an AI grade sitting in "PendingReview" (not yet reviewed) would
    be visible to the student the instant grade_submission ran, defeating the
    entire point of the review gate."""
    is_approved = sub.grade_status == "Approved"
    return SubmissionSummary(
        id=sub.id, file_filename=sub.file_filename, text_body=sub.text_body, submitted_at=sub.submitted_at, is_late=sub.is_late,
        grade=sub.grade if is_approved else None,
        feedback=sub.feedback if is_approved else None,
        grade_status=sub.grade_status,
        misconceptions=(json.loads(sub.misconceptions_json) if (is_approved and sub.misconceptions_json) else None),
        rubric_scores=(json.loads(sub.rubric_scores_json) if (is_approved and sub.rubric_scores_json) else None),
        concept_feedback=_concept_feedback(sub) if is_approved else None,
    )


def _concept_feedback(sub: AssignmentSubmission) -> list[dict]:
    """Per-concept result of THIS submission, for the student's feedback panel.

    Built from the MasteryEvidence rows written when the grade was approved. Each concept
    is flagged `weak` against the same threshold the revision plan uses, and carries the
    teacher-approved study material for it so the panel can say what to revise. Weakest
    first, so the 'work on this' concepts lead."""
    from sqlalchemy.orm import object_session
    from app.database.models import MasteryEvidence, GeneratedContent
    from app.adaptive_engine.service import WEAK_MASTERY_THRESHOLD

    db = object_session(sub)
    if db is None:
        return []
    rows = db.query(MasteryEvidence).filter(
        MasteryEvidence.source_type == "assignment", MasteryEvidence.source_id == sub.id,
    ).all()
    if not rows:
        return []
    ids = {r.concept_node_id for r in rows}
    course_id = rows[0].course_id
    materials: dict[str, list[dict]] = {}
    for item in db.query(GeneratedContent).filter(
        GeneratedContent.course_id == course_id,
        GeneratedContent.status == "Approved",
        GeneratedContent.concept_node_id.in_(ids),
    ).all():
        materials.setdefault(item.concept_node_id, []).append(
            {"content_id": item.id, "content_type": item.content_type, "title": item.title}
        )
    # Where the course's uploaded lectures cover each WEAK concept ("Review in lecture: ...").
    sources: dict[str, list[dict]] = {}
    try:
        from app.rag.sources import find_concept_sources
        course = db.query(Course).filter(Course.id == course_id).first()
        weak_pairs = [(r.concept_node_id, r.concept_name) for r in rows if r.score < WEAK_MASTERY_THRESHOLD]
        if course and weak_pairs:
            sources = find_concept_sources(db, course, weak_pairs)
    except Exception:
        sources = {}
    out = [
        {
            "concept_node_id": r.concept_node_id, "concept_name": r.concept_name,
            "score": round(r.score), "weak": r.score < WEAK_MASTERY_THRESHOLD,
            "materials": materials.get(r.concept_node_id, []),
            "sources": sources.get(r.concept_node_id, []),
        }
        for r in rows
    ]
    out.sort(key=lambda c: c["score"])
    return out


def _is_past_due(assignment: Assignment) -> bool:
    return bool(assignment.due_date and datetime.utcnow() > assignment.due_date)


def _submission_status(sub: Optional[AssignmentSubmission], assignment: Assignment) -> str:
    """Missing / Assigned (nothing handed in yet, after/before the deadline) or
    Submitted / Late / Graded. Graded means the grade was approved and returned."""
    if sub is None:
        return "Missing" if _is_past_due(assignment) else "Assigned"
    if sub.grade_status == "Approved":
        return "Graded"
    return "Late" if sub.is_late else "Submitted"


def _active_student_ids(db: Session, course_id: int) -> list[int]:
    return [e.student_id for e in db.query(Enrollment).filter(
        Enrollment.course_id == course_id, Enrollment.status == "Active").all()]


def _to_response(a: Assignment, current_user: User, is_oversight: bool, db: Optional[Session] = None) -> AssignmentResponse:
    """Build AssignmentResponse; students get their own submission, staff get the submission count."""
    my_submission = None
    submission_count = None

    if current_user.role.lower() == "student":
        sub = next((s for s in a.submissions if s.student_id == current_user.id), None)
        if sub:
            my_submission = _student_facing_submission(sub)
    counts: dict = {}
    if is_oversight or a.teacher_id == current_user.id:
        submission_count = len(a.submissions)
        if db is not None:
            enrolled = set(_active_student_ids(db, a.course_id))
            submitted_ids = {s.student_id for s in a.submissions}
            counts = dict(
                enrolled_count=len(enrolled),
                missing_count=len(enrolled - submitted_ids) if _is_past_due(a) else 0,
                late_count=sum(1 for s in a.submissions if s.is_late),
                to_review_count=sum(1 for s in a.submissions if s.grade_status != "Approved"),
                graded_count=sum(1 for s in a.submissions if s.grade_status == "Approved"),
            )

    return AssignmentResponse(
        id=a.id, course_id=a.course_id, teacher_id=a.teacher_id,
        teacher_name=a.teacher.full_name if a.teacher else None,
        title=a.title, description=a.description, due_date=a.due_date, points=a.points,
        attachment_filename=a.attachment_filename,
        created_at=a.created_at, updated_at=a.updated_at,
        concept_node_id=a.concept_node_id, concept_name=a.concept_name,
        my_submission=my_submission, submission_count=submission_count, **counts,
    )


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
    threading.Thread(target=_notify_assignment_posted_background, args=(course_id, assignment.id), daemon=True).start()

    return _to_response(assignment, current_teacher, is_oversight=True, db=db)


def _get_owned_assignment(db: Session, course_id: int, assignment_id: int, teacher_id: int) -> Assignment:
    """Load an assignment in this course and require that this teacher owns it."""
    assignment = (
        db.query(Assignment)
        .filter(Assignment.id == assignment_id, Assignment.course_id == course_id)
        .first()
    )
    if not assignment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assignment not found")
    if assignment.teacher_id != teacher_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only manage your own assignments.")
    return assignment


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
            s.grade = None
            s.feedback = None
            s.rubric_scores_json = None
            s.pending_result_json = None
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


def _rubric_to_out(rubric: Rubric, db: Session) -> RubricOut:
    """Convert a Rubric row to RubricOut, resolving each criterion's CLO code and summing points."""
    clo_codes = {c.id: c.code for c in db.query(CLO).filter(
        CLO.id.in_([c.clo_id for c in rubric.criteria if c.clo_id])
    ).all()} if rubric.criteria else {}
    criteria = [
        RubricCriterionOut(
            id=c.id, title=c.title, description=c.description, max_points=c.max_points,
            clo_id=c.clo_id, clo_code=clo_codes.get(c.clo_id), order_index=c.order_index,
            levels=[RubricLevelOut.model_validate(lv) for lv in c.levels],
        )
        for c in rubric.criteria
    ]
    return RubricOut(
        id=rubric.id, assignment_id=rubric.assignment_id, status=rubric.status,
        criteria=criteria, total_points=sum(c.max_points for c in criteria),
        created_at=rubric.created_at, updated_at=rubric.updated_at,
    )


@router.post("/{course_id}/assignments/{assignment_id}/rubric/generate", response_model=RubricOut, status_code=status.HTTP_201_CREATED)
def generate_rubric(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """AI-drafts a rubric from the assignment brief, the course's concepts/CLOs, and
    retrieved course material - saved immediately as a "Draft" rubric so the
    teacher can review/edit real criterion rows (see PUT below) rather than a
    throwaway preview object with no ids to edit against. Calling this again on an
    assignment that already has a rubric REPLACES its criteria with a fresh draft -
    the previous ones are gone, same as regenerating any other AI draft in this app."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)

    concepts: list[dict] = []
    clos: list[dict] = []
    if course.catalog_id:
        graph = neo4j_service.get_catalog_graph(course.catalog_id)
        concepts = [{"name": n["name"], "description": n.get("description") or ""} for n in graph.get("nodes", [])]
        clos = [
            {"code": c.code, "title": c.title}
            for c in db.query(CLO).filter(CLO.catalog_id == course.catalog_id).order_by(CLO.code.asc()).all()
        ]

    course_material = ""
    try:
        from app.rag.retrieval import retrieve, format_excerpts
        hits = retrieve(db, course.id, f"{assignment.title}. {assignment.description or ''}", top_k=6)
        course_material = format_excerpts(hits)
    except Exception as e:
        print(f"Warning: retrieval failed while drafting rubric for assignment {assignment.id}: {str(e)}")

    try:
        draft = rubric_service.generate_rubric_draft(
            assignment.title, assignment.description, float(assignment.points or 100),
            concepts, clos, course_material=course_material,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))

    clo_by_code = {c.code: c.id for c in db.query(CLO).filter(CLO.catalog_id == course.catalog_id).all()} if course.catalog_id else {}

    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id).first()
    if rubric:
        rubric.criteria.clear()
        rubric.status = "Draft"
    else:
        rubric = Rubric(assignment_id=assignment_id, created_by_id=current_teacher.id, status="Draft")
        db.add(rubric)
    db.flush()

    for i, c in enumerate(draft["criteria"]):
        criterion = RubricCriterion(
            rubric_id=rubric.id, title=c["title"], description=c.get("description"),
            max_points=c["max_points"], clo_id=clo_by_code.get(c.get("clo_code")), order_index=i,
        )
        db.add(criterion)
        db.flush()  # populate criterion.id before its levels reference it
        levels = c.get("levels") or []
        for j, lv in enumerate(levels):
            # rubric_service returns levels best-to-worst (index 0 = best), but
            # RubricLevel.order_index sorts DESCENDING ("highest order_index
            # first" per its own docstring) - so the best level needs the
            # HIGHEST order_index, not 0.
            db.add(RubricLevel(
                criterion_id=criterion.id, label=lv["label"], points=lv["points"],
                description=lv.get("description"), order_index=len(levels) - 1 - j,
            ))
    db.commit()
    db.refresh(rubric)
    return _rubric_to_out(rubric, db)


@router.get("/{course_id}/assignments/{assignment_id}/rubric", response_model=RubricOut)
def get_rubric(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the assignment's rubric (404 if none) to anyone with course access."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)
    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id).first()
    if not rubric:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This assignment has no rubric yet.")
    return _rubric_to_out(rubric, db)


@router.put("/{course_id}/assignments/{assignment_id}/rubric", response_model=RubricOut)
def save_rubric(
    course_id: int,
    assignment_id: int,
    payload: RubricSaveRequest,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher's edited/approved rubric - full replace of criteria, same "review,
    edit, and approve every AI output" pattern used elsewhere in this app. Once
    status='Published' (the default), grading (see POST .../grade below) uses this
    rubric for every student's submission in the class. Publishing enforces that
    criteria sum to the assignment's point value (a Draft may be mid-edit and
    not sum yet - only Published is actually used to grade)."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    if not payload.criteria:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A rubric needs at least one criterion.")

    if payload.status == "Published" and assignment.points is not None:
        criteria_total = sum(max(0.0, c.max_points) for c in payload.criteria)
        if abs(criteria_total - assignment.points) > RUBRIC_SUM_TOLERANCE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Rubric criteria sum to {criteria_total:g} points, but this assignment is worth "
                    f"{assignment.points} points. Adjust the criteria (or the assignment's point value) "
                    f"so they match before publishing - save as a Draft if you're still editing."
                ),
            )

    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id).first()
    if rubric:
        rubric.criteria.clear()
        rubric.status = payload.status
    else:
        rubric = Rubric(assignment_id=assignment_id, created_by_id=current_teacher.id, status=payload.status)
        db.add(rubric)
    db.flush()

    for i, c in enumerate(payload.criteria):
        max_points = max(0.0, c.max_points)
        criterion = RubricCriterion(
            rubric_id=rubric.id, title=c.title, description=c.description,
            max_points=max_points, clo_id=c.clo_id, order_index=i,
        )
        db.add(criterion)
        db.flush()  # populate criterion.id before its levels reference it
        # Clamp into [0, max_points] the same way the AI draft path does - a
        # teacher hand-editing a level's points shouldn't be able to detach it
        # from its own criterion's max_points.
        levels = c.levels or []
        for j, lv in enumerate(levels):
            db.add(RubricLevel(
                criterion_id=criterion.id, label=lv.label,
                points=max(0.0, min(max_points, lv.points)),
                description=lv.description, order_index=len(levels) - 1 - j,
            ))
    db.commit()
    db.refresh(rubric)
    return _rubric_to_out(rubric, db)


@router.delete("/{course_id}/assignments/{assignment_id}/rubric", status_code=status.HTTP_204_NO_CONTENT)
def delete_rubric(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher deletes the assignment's rubric if one exists."""
    _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id).first()
    if rubric:
        db.delete(rubric)
        db.commit()
    return None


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

    content = download_stored_file(assignment.attachment_url)
    content_type = get_content_type(Path(assignment.attachment_filename).suffix)
    return Response(
        content=content, media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{assignment.attachment_filename}"'},
    )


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
    submission.grade = None
    submission.feedback = None
    submission.rubric_scores_json = None
    submission.pending_result_json = None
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
    content = download_stored_file(submission.file_url)
    content_type = get_content_type(Path(submission.file_filename).suffix)
    return Response(
        content=content, media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{submission.file_filename}"'},
    )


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


def _get_submission_or_404(assignment: Assignment, submission_id: int) -> AssignmentSubmission:
    """Find a submission within an assignment or raise a 404."""
    submission = next((s for s in assignment.submissions if s.id == submission_id), None)
    if not submission:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")
    return submission


def _submission_to_response(s: AssignmentSubmission) -> SubmissionResponse:
    """Teacher-facing view of one submission - unlike _student_facing_submission,
    this always shows the real grade/feedback/status, approved or not, since the
    teacher IS the reviewer the gate exists for."""
    return SubmissionResponse(
        id=s.id, assignment_id=s.assignment_id, student_id=s.student_id,
        student_name=s.student.full_name if s.student else None,
        student_email=s.student.email if s.student else None,
        file_filename=s.file_filename, text_body=s.text_body, submitted_at=s.submitted_at, is_late=s.is_late,
        grade=s.grade, feedback=s.feedback,
        rubric_scores=json.loads(s.rubric_scores_json) if s.rubric_scores_json else None,
        grade_status=s.grade_status,
        similarity=json.loads(s.similarity_json) if s.similarity_json else None,
        misconceptions=_submission_misconceptions(s),
    )


def _submission_misconceptions(s: AssignmentSubmission) -> Optional[list]:
    """Misconceptions for the teacher view: the approved list if the grade is approved,
    otherwise whatever the still-pending AI draft found."""
    if s.misconceptions_json:
        return json.loads(s.misconceptions_json)
    if s.pending_result_json:
        return json.loads(s.pending_result_json).get("misconceptions") or None
    return None


def _acquire_grading_lock(db: Session, submission_id: int) -> bool:
    """Atomic single-flight guard against two near-simultaneous "Grade"/"Re-grade"
    requests running the AI call (and its DB writes) concurrently for the same
    submission - a plain "check then write" in Python has a race window between
    the check and the write; a conditional UPDATE does not, since the database
    itself only lets one of two concurrent UPDATEs win the row. A lock older than
    GRADING_LOCK_TIMEOUT_SECONDS is treated as abandoned (e.g. the process
    crashed mid-grade) rather than wedging the submission un-gradeable forever.
    Returns True if the lock was acquired (caller must clear it in a finally)."""
    now = datetime.utcnow()
    stale_cutoff = now - timedelta(seconds=GRADING_LOCK_TIMEOUT_SECONDS)
    acquired = (
        db.query(AssignmentSubmission)
        .filter(
            AssignmentSubmission.id == submission_id,
            or_(AssignmentSubmission.grading_locked_at.is_(None), AssignmentSubmission.grading_locked_at < stale_cutoff),
        )
        .update({"grading_locked_at": now}, synchronize_session=False)
    )
    db.commit()
    return acquired > 0


def _release_grading_lock(db: Session, submission_id: int) -> None:
    """Clear the grading lock so the submission can be graded again."""
    db.query(AssignmentSubmission).filter(AssignmentSubmission.id == submission_id).update(
        {"grading_locked_at": None}, synchronize_session=False
    )
    db.commit()


@router.post(
    "/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade",
    response_model=SubmissionResponse,
)
def grade_submission(
    course_id: int,
    assignment_id: int,
    submission_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Runs AI concept-level grading on one submission: extracts its text, compares
    it against the course's knowledge-graph concepts, and drafts a grade + explainable
    per-concept feedback. The result lands in "PendingReview", not visible to the
    student and with no downstream side effects (ConceptMastery, CLO attainment,
    gamification points, notification) yet - those all run only once a teacher
    actually approves it (see approve_grade below), so a bad or malicious AI grade
    a teacher rejects never leaves a trace in the student's own records. Safe to
    call again on an already-graded submission (e.g. after a resubmission) - it
    simply overwrites the previous pending result."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    submission = _get_submission_or_404(assignment, submission_id)

    if not _acquire_grading_lock(db, submission_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This submission is already being graded - try again shortly.",
        )

    try:
        try:
            # Typed answers are used as-is; uploaded files are downloaded and extracted.
            submission_text = grading_service.get_submission_text(submission)
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Could not extract text from this submission ({submission.file_filename or 'typed answer'}): {str(e)}",
            )

        concepts: list[dict] = []
        if course.catalog_id:
            graph = neo4j_service.get_catalog_graph(course.catalog_id)
            concepts = [{"name": n["name"], "description": n.get("description") or ""} for n in graph.get("nodes", [])]

        # Retrieve what this course actually taught about the assignment topic, so grading
        # judges the student against their own course rather than the model's general
        # knowledge of the subject. Best-effort - a course with no uploaded material still
        # grades against the brief, exactly as before.
        course_material = ""
        try:
            from app.rag.retrieval import retrieve, format_excerpts
            hits = retrieve(
                db, course.id,
                f"{assignment.title}. {assignment.description or ''}",
                top_k=6,
            )
            course_material = format_excerpts(hits)
        except Exception as e:
            print(f"Warning: retrieval failed while grading submission {submission.id}, grading ungrounded: {str(e)}")

        # A "Published" rubric is what grading actually uses - a still-Draft one (not
        # yet reviewed by the teacher) is deliberately ignored here, same review-gate
        # as every other AI output in this app.
        rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id, Rubric.status == "Published").first()
        rubric_criteria_for_prompt = (
            [
                {
                    "id": c.id, "title": c.title, "description": c.description, "max_points": c.max_points,
                    "levels": [{"id": lv.id, "label": lv.label, "points": lv.points, "description": lv.description} for lv in c.levels],
                }
                for c in rubric.criteria
            ]
            if rubric else None
        )

        try:
            result = grading_service.grade_submission_text(
                assignment.title, assignment.description, submission_text, concepts,
                course_material=course_material, rubric_criteria=rubric_criteria_for_prompt,
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        except RuntimeError as e:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))

        breakdown = None
        if rubric:
            clo_by_id = {c.id: c for c in rubric.criteria if c.clo_id}
            breakdown = [
                {**cs, "clo_id": (clo_by_id.get(cs.get("criterion_id")).clo_id if clo_by_id.get(cs.get("criterion_id")) else None)}
                for cs in result.get("criterion_scores", [])
            ]

        submission.grade = result["overall_grade"]
        submission.feedback = grading_service.format_feedback_text(result)
        submission.rubric_scores_json = json.dumps(breakdown) if breakdown is not None else None
        submission.pending_result_json = json.dumps(result)
        submission.grade_status = "PendingReview"
        db.commit()
        db.refresh(submission)
    finally:
        _release_grading_lock(db, submission_id)

    return _submission_to_response(submission)


@router.patch(
    "/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade",
    response_model=SubmissionResponse,
)
def override_grade(
    course_id: int,
    assignment_id: int,
    submission_id: int,
    payload: ManualGradeUpdate,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher review/approval step: replace or correct the AI-suggested grade and
    feedback with the teacher's own final call, per the proposal's requirement that
    teachers can "review, edit, and approve all AI-generated outputs". Does not
    touch ConceptMastery - that per-concept signal stays whatever the AI grading
    pass computed, since a teacher overriding the single overall number/feedback
    isn't necessarily correcting each concept's score. An explicit human decision
    like this clears any pending AI draft and is immediately Approved - no further
    gate, same end state as approve_grade below."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    submission = _get_submission_or_404(assignment, submission_id)

    submission.grade = max(0.0, min(100.0, payload.grade))
    submission.feedback = payload.feedback
    submission.grade_status = "Approved"
    submission.pending_result_json = None
    db.commit()
    db.refresh(submission)

    try:
        create_notification(
            db, submission.student_id, NotificationType.ASSIGNMENT_GRADED,
            title=f"'{assignment.title}' grade updated",
            message=f"Your teacher updated your grade to {round(submission.grade)}/100 in {course.name}.",
            link=f"/course/{course_id}",
        )
    except Exception as e:
        print(f"Warning: failed to notify student of grade override: {str(e)}")

    return _submission_to_response(submission)


@router.post(
    "/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade/approve",
    response_model=SubmissionResponse,
)
def approve_grade(
    course_id: int,
    assignment_id: int,
    submission_id: int,
    payload: Optional[GradeApproveRequest] = None,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher review step: turns a PendingReview AI grade into the student's real,
    visible grade - the gate every AI output in this app goes through before a
    student sees it. Only now do the grade's downstream side effects actually run
    (CLO attainment/PLO rollup, ConceptMastery, gamification points, notification) -
    running them at grade_submission time would have let a since-rejected AI draft
    permanently pollute a student's mastery/attainment history."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    submission = _get_submission_or_404(assignment, submission_id)

    if submission.grade_status != "PendingReview" or not submission.pending_result_json:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This submission has no pending AI grade to approve.",
        )

    result = json.loads(submission.pending_result_json)
    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id, Rubric.status == "Published").first()

    # Level overrides are resolved against the rubric's own RubricLevel rows, never
    # against the AI's echoed copy of them in pending_result_json - same "the level
    # IS the score, from the rubric itself" rule grading_service.py already applies.
    if payload and payload.criterion_levels and rubric:
        levels_by_criterion = {c.id: {lv.id: lv for lv in c.levels} for c in rubric.criteria}
        overrides = {
            o["criterion_id"]: o["level_id"] for o in payload.criterion_levels
            if isinstance(o, dict) and "criterion_id" in o and "level_id" in o
        }
        for cs in result.get("criterion_scores", []):
            chosen_level = levels_by_criterion.get(cs.get("criterion_id"), {}).get(overrides.get(cs.get("criterion_id")))
            if chosen_level is None:
                continue
            cs["points_earned"] = chosen_level.points
            cs["level_id"] = chosen_level.id
            cs["level_label"] = chosen_level.label

    clo_by_id = {c.id: c for c in rubric.criteria if c.clo_id} if rubric else {}
    if rubric:
        total_possible = sum(c.max_points for c in rubric.criteria) or 1.0
        total_earned = sum(cs.get("points_earned", 0) for cs in result.get("criterion_scores", []))
        result["overall_grade"] = max(0.0, min(100.0, (total_earned / total_possible) * 100))

    if payload and payload.overall_feedback is not None:
        result["overall_feedback"] = payload.overall_feedback

    breakdown = (
        [{**cs, "clo_id": (clo_by_id.get(cs.get("criterion_id")).clo_id if clo_by_id.get(cs.get("criterion_id")) else None)}
         for cs in result.get("criterion_scores", [])]
        if rubric else None
    )

    submission.grade = result["overall_grade"]
    submission.feedback = grading_service.format_feedback_text(result)
    submission.rubric_scores_json = json.dumps(breakdown) if breakdown is not None else None
    submission.misconceptions_json = json.dumps(result.get("misconceptions") or [])
    submission.grade_status = "Approved"
    submission.pending_result_json = None

    touched_clo_ids: set = set()
    for cs in (breakdown or []):
        crit_clo = clo_by_id.get(cs.get("criterion_id"))
        if not crit_clo:
            continue
        touched_clo_ids.add(crit_clo.clo_id)
        pct = (cs["points_earned"] / cs["max_points"] * 100) if cs.get("max_points") else 0.0
        db.add(CLOAttainmentEvidence(
            student_id=submission.student_id, course_id=course_id, clo_id=crit_clo.clo_id,
            source_type="assignment", source_id=submission.id, score=pct,
        ))
        attainment = db.query(CLOAttainment).filter(
            CLOAttainment.student_id == submission.student_id,
            CLOAttainment.course_id == course_id,
            CLOAttainment.clo_id == crit_clo.clo_id,
        ).first()
        if attainment is None:
            db.add(CLOAttainment(
                student_id=submission.student_id, course_id=course_id, clo_id=crit_clo.clo_id,
                attainment_score=pct, evidence_count=1,
            ))
            # Flush now: several criteria can map to the same CLO, and without this
            # the next iteration's query can't see the pending row and inserts a
            # duplicate (UniqueViolation on uq_student_course_clo_attainment -> 500).
            db.flush()
        else:
            attainment.attainment_score = (
                (attainment.attainment_score * attainment.evidence_count) + pct
            ) / (attainment.evidence_count + 1)
            attainment.evidence_count += 1

    if course.catalog_id:
        for c in result.get("concept_scores", []):
            node_id = build_node_id(course.catalog_id, c.get("concept_name", ""))
            mastery_service.record_evidence(
                db, submission.student_id, course_id, course.catalog_id,
                node_id, c.get("concept_name", ""), float(c.get("score", 0)),
                source_type="assignment", source_id=submission.id,
            )

    gamification_service.award_points(
        db, submission.student_id, course_id, round(submission.grade / 10),
        reason=f"Graded: {assignment.title}", source_type="assignment", source_id=submission.id,
    )

    if touched_clo_ids:
        db.flush()
        for clo_id in touched_clo_ids:
            outcomes_service.recompute_plo_attainment(db, submission.student_id, clo_id)

    db.commit()
    db.refresh(submission)

    try:
        create_notification(
            db, submission.student_id, NotificationType.ASSIGNMENT_GRADED,
            title=f"'{assignment.title}' has been graded",
            message=f"You scored {round(submission.grade)}/100 in {course.name}. Open the assignment to see concept-level feedback.",
            link=f"/course/{course_id}",
        )
    except Exception as e:
        print(f"Warning: failed to notify student of grading: {str(e)}")

    return _submission_to_response(submission)


@router.post(
    "/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade/reject",
    response_model=SubmissionResponse,
)
def reject_grade(
    course_id: int,
    assignment_id: int,
    submission_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Discards a PendingReview AI grade entirely - the teacher considers it
    unusable and would rather grade manually (see override_grade) or re-run AI
    grading from scratch (see grade_submission). Nothing from a rejected draft
    was ever visible to the student (see _student_facing_submission), so this
    simply resets the submission back to Ungraded."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    submission = _get_submission_or_404(assignment, submission_id)

    if submission.grade_status != "PendingReview":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This submission has no pending AI grade to reject.",
        )

    submission.grade = None
    submission.feedback = None
    submission.rubric_scores_json = None
    submission.pending_result_json = None
    submission.grade_status = "Ungraded"
    db.commit()
    db.refresh(submission)

    return _submission_to_response(submission)
