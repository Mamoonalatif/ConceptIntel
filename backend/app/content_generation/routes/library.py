"""The generated-content library: list, read, edit, refine, review, delete (mounted under /courses).

Endpoints:
  GET    /courses/{course_id}/content-concepts                 - concepts available to generate for, with parents resolved
  GET    /courses/{course_id}/content                          - list generated items (students see Approved only)
  GET    /courses/{course_id}/content/{content_id}             - read one generated item
  GET    /courses/{course_id}/content/{content_id}/attempts    - teacher view of every student attempt at a quiz
  PATCH  /courses/{course_id}/content/{content_id}             - teacher edit of title/payload
  POST   /courses/{course_id}/content/{content_id}/refine      - AI-refine a pending assignment draft
  POST   /courses/{course_id}/content/{content_id}/review      - approve/reject an item
  DELETE /courses/{course_id}/content/{content_id}             - delete an item the teacher owns
"""
import io
import json
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404
from app.database.connection import get_db
from app.database.models import GeneratedContent, QuizAttempt, User
from app.content_generation.schemas import (
    GeneratedContentOut, ReviewContentRequest, EditContentRequest, RefineContentRequest, ContentAttemptSummary,
)
from app.content_generation import service as generation_service
from app.content_generation.routes.common import _get_owned_content, _to_out, _to_out_many
from app.auth.routes import get_current_user, get_current_teacher
from app.courses.access import assert_course_access
from app.knowledge_graph.services import neo4j_service
from app.notifications.service import notify_course_students
from app.notifications.types import NotificationType

router = APIRouter()


# UI→API: ConceptGames.tsx · fetchConcepts() → contentGenerationService.listConcepts
# UI→API: QuestionBank.tsx · load() → contentGenerationService.listConcepts
@router.get("/{course_id}/content-concepts")
def list_generatable_concepts(
    course_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Concepts available to generate content for, shaped for a picker.

    Returns each concept with its direct prerequisites already resolved, so the UI can
    offer "generate for the parent concept instead" without a second round-trip per
    concept, and can disable that option for concepts that have no parent.

    Sorted by importance so the most foundational concepts head the list, which is
    almost always what a teacher wants to build material for first.
    """
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)
    if not course.catalog_id:
        return []

    graph = neo4j_service.get_catalog_graph(course.catalog_id)
    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])

    # prerequisite -> dependent, so the parents of X are the sources of edges into X.
    parents_by_child: dict[str, list[str]] = {}
    for e in edges:
        parents_by_child.setdefault(e["target"], []).append(e["source"])

    by_id = {n.get("id"): n for n in nodes}
    out = []
    for n in nodes:
        parent_ids = parents_by_child.get(n.get("id"), [])
        parents = [
            {"id": pid, "name": by_id[pid].get("name")}
            for pid in parent_ids if pid in by_id
        ]
        out.append({
            "id": n.get("id"),
            "name": n.get("name"),
            "description": n.get("description") or "",
            "difficulty": n.get("difficulty") or "Medium",
            "importance_score": n.get("importance_score") or 5,
            "parents": parents,
            "has_parent": bool(parents),
        })
    out.sort(key=lambda c: (-(c["importance_score"] or 0), (c["name"] or "").lower()))
    return out


# UI→API: Assignments.tsx · openComposer() → contentGenerationService.list
# UI→API: ContentGeneration.tsx · fetchItems() → contentGenerationService.list
# UI→API: ContentLibrary.tsx · "Refresh" button (load) → contentGenerationService.list
# UI→API: QuestionBank.tsx · load() → contentGenerationService.list
@router.get("/{course_id}/content", response_model=list[GeneratedContentOut])
def list_content(
    course_id: int,
    content_type: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Teachers/oversight roles see every item regardless of status; students only
    ever see Approved items - the review gate is enforced here, not just in the UI."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)

    query = db.query(GeneratedContent).filter(GeneratedContent.course_id == course_id)
    if content_type:
        query = query.filter(GeneratedContent.content_type == content_type)
    if current_user.role.lower() == "student":
        query = query.filter(GeneratedContent.status == "Approved")
    items = query.order_by(GeneratedContent.created_at.desc()).all()
    return _to_out_many(items, db)


# UI→API: ContentViewerPage.tsx · badgeClassFor() → contentGenerationService.get
@router.get("/{course_id}/content/{content_id}", response_model=GeneratedContentOut)
def get_content(
    course_id: int,
    content_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Returns one generated item (access rules are enforced inside)."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)
    item = db.query(GeneratedContent).filter(
        GeneratedContent.id == content_id, GeneratedContent.course_id == course_id
    ).first()
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content item not found")
    if current_user.role.lower() == "student" and item.status != "Approved":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This content hasn't been approved yet.")
    return _to_out(item, db)


def build_pptx(title: str, slides: list) -> bytes:
    """A PowerPoint file for a generated slide deck: one slide per entry, bullets as body text, speaker notes in the notes pane."""
    from pptx import Presentation
    from pptx.util import Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = 12192000, 6858000  # 16:9
    for i, sl in enumerate(slides):
        if i == 0:
            slide = prs.slides.add_slide(prs.slide_layouts[0])
            slide.shapes.title.text = sl.get("title") or title
            body = slide.placeholders[1].text_frame
            body.text = (sl.get("bullets") or [""])[0]
            for b in (sl.get("bullets") or [])[1:]:
                body.add_paragraph().text = b
        else:
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = sl.get("title", "")
            body = slide.placeholders[1].text_frame
            bullets = sl.get("bullets") or [""]
            body.text = bullets[0]
            for b in bullets[1:]:
                body.add_paragraph().text = b
            for p in body.paragraphs:
                for r in p.runs:
                    r.font.size = Pt(24)
        note = (sl.get("speaker_notes") or "").strip()
        if sl.get("visual"):
            note = f"{note}\n\nSuggested visual: {sl['visual']}".strip()
        if note:
            slide.notes_slide.notes_text_frame.text = note
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


@router.get("/{course_id}/content/{content_id}/export-pptx")
def export_slides_pptx(
    course_id: int,
    content_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Downloads a generated slide deck as a .pptx (same access rules as reading the item)."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)
    item = db.query(GeneratedContent).filter(
        GeneratedContent.id == content_id, GeneratedContent.course_id == course_id
    ).first()
    if not item or item.content_type != "slides":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Slide deck not found")
    if current_user.role.lower() == "student" and item.status != "Approved":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This content hasn't been approved yet.")
    slides = (json.loads(item.payload_json or "{}")).get("slides") or []
    if not slides:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This deck has no slides.")
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", item.title or "slides")[:80] or "slides"
    return Response(
        content=build_pptx(item.title or "Slides", slides),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition": f'attachment; filename="{name}.pptx"'},
    )


# UI→API: ContentViewerPage.tsx · badgeClassFor() → contentGenerationService.attempts
@router.get("/{course_id}/content/{content_id}/attempts", response_model=list[ContentAttemptSummary])
def list_content_attempts(
    course_id: int,
    content_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Every student attempt at one generated quiz/MCQ set.

    Teacher-only: it names students and exposes their scores. correct_count is
    recomputed from the stored answers against the live answer key rather than being
    read from a stored counter, so an item edited after students sat it reports what
    those answers are worth NOW - which is the number a teacher is actually asking
    about when they open this.
    """
    course = _get_course_or_404(db, course_id)
    if course.teacher_id != current_teacher.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="You are not the instructor of this course."
        )

    item = db.query(GeneratedContent).filter(
        GeneratedContent.id == content_id, GeneratedContent.course_id == course_id
    ).first()
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content item not found")

    try:
        questions = json.loads(item.payload_json).get("questions") or []
    except (json.JSONDecodeError, TypeError):
        questions = []

    rows = (
        db.query(QuizAttempt, User.full_name)
        .join(User, QuizAttempt.student_id == User.id)
        .filter(QuizAttempt.content_id == content_id)
        .order_by(QuizAttempt.completed_at.desc())
        .all()
    )

    out = []
    for attempt, name in rows:
        try:
            answers = json.loads(attempt.answers_json) or []
        except (json.JSONDecodeError, TypeError):
            answers = []
        correct = sum(
            1 for q, a in zip(questions, answers) if a == q.get("correct_index")
        )
        out.append(ContentAttemptSummary(
            id=attempt.id, student_id=attempt.student_id, student_name=name,
            score=attempt.score, correct_count=correct,
            total_count=len(questions) or len(answers),
            completed_at=attempt.completed_at,
        ))
    return out


# UI→API: ContentEditor.tsx · "Save changes" button (save) → contentGenerationService.edit
@router.patch("/{course_id}/content/{content_id}", response_model=GeneratedContentOut)
def edit_content(
    course_id: int,
    content_id: int,
    payload: EditContentRequest,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher correction pass before approving - e.g. fixing a wrong MCQ answer
    or rewording a flashcard, without a full AI regeneration."""
    item = _get_owned_content(db, course_id, content_id, current_teacher.id)
    if payload.title is not None:
        item.title = payload.title
    if payload.payload is not None:
        item.payload_json = json.dumps(payload.payload)
    db.commit()
    db.refresh(item)
    return _to_out(item, db)


# UI→API: ContentViewers.tsx · "Refining" button (handleRefine) → contentGenerationService.refine
@router.post("/{course_id}/content/{content_id}/refine", response_model=GeneratedContentOut)
def refine_content(
    course_id: int,
    content_id: int,
    payload: RefineContentRequest,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """AI-refine a still-pending draft with a targeted instruction (e.g. "add a
    citations criterion") - as opposed to PATCH's direct manual field edit, or
    re-running /generate from scratch. Currently only implemented for
    content_type="assignment"; other types can be added the same way once there's
    a matching refine_* service function for them."""
    item = _get_owned_content(db, course_id, content_id, current_teacher.id)
    if item.content_type != "assignment":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="AI refinement is currently only available for assignment drafts.",
        )

    current_draft = json.loads(item.payload_json)
    try:
        refined = generation_service.refine_assignment_draft(current_draft, payload.instruction)
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))

    item.title = refined.get("title") or item.title
    item.payload_json = json.dumps(refined)
    db.commit()
    db.refresh(item)
    return _to_out(item, db)


# UI→API: ContentGeneration.tsx · "Approve" button (handleReview) → contentGenerationService.review
# UI→API: ContentLibrary.tsx · "Busy" button (bulkReview) → contentGenerationService.review
# UI→API: ContentLibrary.tsx · review() → contentGenerationService.review
@router.post("/{course_id}/content/{content_id}/review", response_model=GeneratedContentOut)
def review_content(
    course_id: int,
    content_id: int,
    decision: ReviewContentRequest,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher approves or rejects a generated item - approval is what makes it
    visible to students (see list_content's student-side status filter)."""
    course = _get_course_or_404(db, course_id)
    item = _get_owned_content(db, course_id, content_id, current_teacher.id)
    if item.content_type == "assignment" and decision.approve:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Use POST .../content/{content_id}/create-assignment to approve an assignment draft - "
                   "approving it here would mark it Approved without ever creating the real Assignment/Rubric.",
        )
    if decision.approve and not (item.grounded_excerpts or 0):
        # Students only ever see material that was based on the course's own content. Older items
        # written before grounding was mandatory can be rejected or regenerated, but not approved.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="This item was generated without any course material behind it, so it can't be approved. "
                   "Upload and process lecture files for this course, then regenerate it.",
        )
    item.status = "Approved" if decision.approve else "Rejected"
    item.reviewed_by_id = current_teacher.id
    item.review_notes = decision.notes
    from datetime import datetime
    item.reviewed_at = datetime.utcnow()
    db.commit()
    db.refresh(item)

    if decision.approve:
        try:
            notify_course_students(
                db, course_id, NotificationType.NEW_COURSE_CONTENT,
                title=f"New {item.content_type.replace('_', ' ')}: {item.concept_name}",
                message=f"'{item.title}' is now available in {course.name}.",
                link=f"/course/{course_id}",
            )
        except Exception as e:
            print(f"Warning: failed to notify students of new content: {str(e)}")

    return _to_out(item, db)


# UI→API: ContentGeneration.tsx · "Delete" button (handleDelete) → contentGenerationService.remove
# UI→API: ContentLibrary.tsx · "Delete" button (bulkDelete) → contentGenerationService.remove
# UI→API: ContentLibrary.tsx · remove() → contentGenerationService.remove
@router.delete("/{course_id}/content/{content_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_content(
    course_id: int,
    content_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Deletes a generated item owned by the current teacher."""
    item = _get_owned_content(db, course_id, content_id, current_teacher.id)
    db.delete(item)
    db.commit()
    return None
