"""Assignment drafts: Word download and conversion into a real Assignment (mounted under /courses).

Endpoints:
  GET  /courses/{course_id}/content/{content_id}/assignment-docx    - download an assignment draft as a Word document
  POST /courses/{course_id}/content/{content_id}/create-assignment  - turn an approved draft into an Assignment + Published Rubric (201)
"""
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404
from app.database.connection import get_db
from app.database.models import User, CLO, Assignment, Rubric, RubricCriterion, RubricLevel
from app.content_generation.schemas import CreatedAssignmentOut, CreateAssignmentRequest
from app.content_generation.routes.common import _get_owned_content
from app.assignments.docx_builder import build_assignment_docx
from app.auth.routes import get_current_teacher
from app.notifications.service import notify_course_students
from app.notifications.types import NotificationType
from app.upload.services import store_file

router = APIRouter()


# UI→API: ContentViewers.tsx · "Download Word" button (handleDownload) → contentGenerationService.assignmentDocxUrl
@router.get("/{course_id}/content/{content_id}/assignment-docx")
def download_assignment_docx(
    course_id: int,
    content_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher downloads an assignment draft as a formal Word document (assignment
    handout + detailed rubric) - the same file that is attached when it is posted."""
    course = _get_course_or_404(db, course_id)
    item = _get_owned_content(db, course_id, content_id, current_teacher.id)
    if item.content_type != "assignment":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This content item is not an assignment draft.")
    if not (item.grounded_excerpts or 0):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="This draft was generated without any course material behind it, so it can't become an assignment. "
                   "Upload and process lecture files for this course, then regenerate it.",
        )
    draft = json.loads(item.payload_json)
    docx_bytes = build_assignment_docx(draft, course.name, course.code, course.semester, current_teacher.full_name)
    safe_name = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in (draft.get("title") or "Assignment")).strip() or "Assignment"
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.docx"'},
    )


# UI→API: Assignments.tsx · "Post Assignment" button (handlePost) → contentGenerationService.createAssignmentFromContent
# UI→API: ContentViewers.tsx · "Posting" button (handlePostNow) → contentGenerationService.createAssignmentFromContent
@router.post("/{course_id}/content/{content_id}/create-assignment", response_model=CreatedAssignmentOut, status_code=status.HTTP_201_CREATED)
def create_assignment_from_content(
    course_id: int,
    content_id: int,
    payload: Optional[CreateAssignmentRequest] = None,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Turns an "assignment"-type generated draft into a real Assignment + a
    Published Rubric, the same one-rubric-per-assignment shared across every
    student's submission that app/assignments/routes.py grades against. The
    draft itself (title/instructions/points/criteria) was AI-written and is
    already sitting in front of the teacher in the content library for review
    before this is clicked - this action is the "approve" step, same as
    /review is for every other content type, just producing a different kind
    of row."""
    from datetime import datetime

    course = _get_course_or_404(db, course_id)
    item = _get_owned_content(db, course_id, content_id, current_teacher.id)
    if item.content_type != "assignment":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This content item is not an assignment draft.")

    # Idempotent: nothing below previously checked whether this draft already
    # had an Assignment, so a double-click (or a retry after a slow/ambiguous
    # response) created two separate Assignment + Rubric rows for the same
    # draft. Returning the existing one instead means calling this twice is
    # always safe.
    existing = db.query(Assignment).filter(Assignment.source_content_id == item.id).first()
    if existing:
        existing_rubric = db.query(Rubric).filter(Rubric.assignment_id == existing.id).first()
        return CreatedAssignmentOut(
            assignment_id=existing.id, course_id=existing.course_id,
            rubric_id=existing_rubric.id if existing_rubric else 0,
        )

    draft = json.loads(item.payload_json)
    # The teacher may have edited title/description/due date/points on the Assignments
    # tab before posting - anything they left out falls back to the AI draft.
    overrides = payload or CreateAssignmentRequest()
    final_title = (overrides.title or "").strip() or draft["title"]
    final_description = overrides.description if overrides.description is not None else draft["instructions"]
    final_points = overrides.points if overrides.points is not None else (
        round(draft["points"]) if draft.get("points") is not None else None
    )
    assignment = Assignment(
        course_id=course_id, teacher_id=current_teacher.id,
        title=final_title, description=final_description, due_date=overrides.due_date,
        # `or 0 ... or None` collapsed a genuine 0-point draft to NULL (0 is falsy
        # in Python, same as missing) - `is not None` distinguishes "really absent"
        # from "the AI actually drafted 0 points".
        points=final_points,
        concept_node_id=item.concept_node_id, concept_name=item.concept_name,
        source_content_id=item.id,
    )
    db.add(assignment)
    db.flush()

    clo_by_code = {c.code: c.id for c in db.query(CLO).filter(CLO.catalog_id == item.catalog_id).all()}
    rubric = Rubric(assignment_id=assignment.id, created_by_id=current_teacher.id, status="Published")
    db.add(rubric)
    db.flush()
    for i, c in enumerate(draft.get("criteria") or []):
        criterion = RubricCriterion(
            rubric_id=rubric.id, title=c["title"], description=c.get("description"),
            max_points=max(0.0, float(c.get("max_points") or 0)),
            clo_id=clo_by_code.get(c.get("clo_code")), order_index=i,
        )
        db.add(criterion)
        db.flush()
        # Performance levels (Excellent/Good/Fair/Poor) drafted with the assignment
        # become real RubricLevel rows so AI grading picks a level, not a free number.
        # order_index mirrors the rubric grid: highest points first.
        for j, lv in enumerate(sorted(c.get("levels") or [], key=lambda l: -float(l.get("points") or 0))):
            db.add(RubricLevel(
                criterion_id=criterion.id, label=lv["label"], points=float(lv.get("points") or 0),
                description=lv.get("description"), order_index=len(c["levels"]) - j,
            ))

    # Attach the formal Word handout (assignment + detailed rubric) so students
    # download exactly the document the teacher reviewed. Best-effort: a storage
    # hiccup must not block posting the assignment itself.
    try:
        docx_bytes = build_assignment_docx(
            draft, course.name, course.code, course.semester, current_teacher.full_name,
            due_date=assignment.due_date, title=assignment.title,
            total_marks=assignment.points if assignment.points is not None else draft.get("points"),
        )
        safe_name = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in assignment.title).strip() or "Assignment"
        assignment.attachment_url = store_file(docx_bytes, f"{safe_name}.docx", ".docx", f"assignments/{course_id}")
        assignment.attachment_filename = f"{safe_name}.docx"
    except Exception as e:
        print(f"Warning: failed to attach Word document to assignment: {str(e)}")

    # Approving the draft this way is equivalent to /review's approve=True for
    # every other content type - the item is no longer just a pending draft,
    # it has become a real assignment.
    item.status = "Approved"
    item.reviewed_by_id = current_teacher.id
    item.reviewed_at = datetime.utcnow()
    db.commit()
    db.refresh(assignment)
    db.refresh(rubric)

    # Unlike every other content type's /review approve=True path, this endpoint
    # never notified students at all - an AI-drafted assignment went live silently
    # while a manually-created one (assignments/routes.py create_assignment)
    # always notifies. Match that behavior.
    try:
        notify_course_students(
            db, course_id, NotificationType.ASSIGNMENT_POSTED,
            title=f"New assignment: {assignment.title}",
            message=f"'{assignment.title}' has been posted in {course.name}.",
            link=f"/course/{course_id}",
        )
    except Exception as e:
        print(f"Warning: failed to notify students of new assignment {assignment.id}: {str(e)}")

    return CreatedAssignmentOut(assignment_id=assignment.id, course_id=course_id, rubric_id=rubric.id)
