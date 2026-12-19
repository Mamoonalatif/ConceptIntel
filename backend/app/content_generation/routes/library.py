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
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import and_, or_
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
        # Approved material, plus the student's own private practice sets.
        query = query.filter(or_(
            GeneratedContent.status == "Approved",
            and_(GeneratedContent.status == "Private", GeneratedContent.created_by_teacher_id == current_user.id),
        ))
    else:
        query = query.filter(GeneratedContent.status != "Private")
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
    if item.status == "Private" and item.created_by_teacher_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content item not found")
    if current_user.role.lower() == "student" and item.status not in ("Approved", "Private"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This content hasn't been approved yet.")
    return _to_out(item, db)


def _body_size(bullets: list) -> int:
    """Font size (pt) that keeps a slide's bullets on the slide: bigger for short slides, smaller for dense ones."""
    chars = sum(len(b) for b in bullets) + 20 * len(bullets)
    return 26 if chars <= 260 else 22 if chars <= 420 else 20 if chars <= 560 else 18 if chars <= 700 else 16


NAVY, TEAL, AMBER = "1F3A5F", "2A9D8F", "E9A23B"
LOGO_PATH = Path(__file__).resolve().parents[3] / "assets" / "university_logo.png"  # drop the university's logo here


def _rgb(hex_: str):
    from pptx.dml.color import RGBColor
    return RGBColor.from_string(hex_)


def _add_text(slide, left, top, width, height, text, size, color, bold=False, align=None, font="Calibri"):
    from pptx.util import Pt
    box = slide.shapes.add_textbox(left, top, width, height)
    tf = box.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    if align is not None:
        p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.size, run.font.bold, run.font.name = Pt(size), bold, font
    run.font.color.rgb = _rgb(color)
    return box


def _bullets(slide, left, top, width, height, bullets, size, color):
    """A text box of real bulleted paragraphs (hanging indent), wrapping inside the box."""
    from pptx.util import Pt
    from pptx.oxml.ns import qn
    from lxml import etree
    box = slide.shapes.add_textbox(left, top, width, height)
    tf = box.text_frame
    tf.word_wrap = True
    for i, text in enumerate(bullets):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(size * 0.6)
        pPr = p._p.get_or_add_pPr()
        pPr.set("marL", str(int(size * 12700 * 1.1)))
        pPr.set("indent", str(-int(size * 12700 * 1.1)))
        for tag, attrs in (("a:buClr", None), ("a:buFont", {"typeface": "Arial"}), ("a:buChar", {"char": "\u25CF"})):
            el = etree.SubElement(pPr, qn(tag), attrs or {})
            if tag == "a:buClr":
                etree.SubElement(el, qn("a:srgbClr"), {"val": TEAL})
        run = p.add_run()
        run.text = text
        run.font.size, run.font.name = Pt(size), "Calibri"
        run.font.color.rgb = _rgb(color)
    return box


def _draw_diagram(slide, d: dict, left, top, width, height):
    """Draws a flowchart (boxes joined by arrows, top to bottom) or a table inside the given area, as native PowerPoint shapes."""
    from pptx.util import Pt, Emu
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    cap = (d.get("caption") or "").strip()
    if cap:
        _add_text(slide, left, top, width, Emu(380000), cap, 14, "64748B")
        top, height = top + Emu(400000), height - Emu(400000)
    if d.get("type") == "flow":
        steps = d.get("steps") or []
        n = len(steps)
        gap = Emu(260000)
        box_h = int(min(Emu(760000), (height - gap * (n - 1)) / n))
        for i, text in enumerate(steps):
            y = top + i * (box_h + gap)
            box = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left + Emu(300000), y, width - Emu(600000), box_h)
            box.fill.solid()
            box.fill.fore_color.rgb = _rgb(TEAL if i % 2 == 0 else NAVY)
            box.line.fill.background()
            tf = box.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            r = p.add_run()
            r.text = text
            r.font.size, r.font.bold, r.font.name = Pt(16), True, "Calibri"
            r.font.color.rgb = _rgb("FFFFFF")
            if i < n - 1:
                arrow = slide.shapes.add_shape(MSO_SHAPE.DOWN_ARROW, left + width // 2 - Emu(110000), y + box_h + Emu(20000), Emu(220000), gap - Emu(40000))
                arrow.fill.solid()
                arrow.fill.fore_color.rgb = _rgb(AMBER)
                arrow.line.fill.background()
    elif d.get("type") == "table":
        headers, rows = d.get("headers") or [], d.get("rows") or []
        row_h = Emu(480000)
        tbl = slide.shapes.add_table(len(rows) + 1, len(headers), left, top, width, row_h * (len(rows) + 1)).table
        for c, h in enumerate(headers):
            cell = tbl.cell(0, c)
            cell.text = h
            cell.fill.solid()
            cell.fill.fore_color.rgb = _rgb(NAVY)
            for para in cell.text_frame.paragraphs:
                for r in para.runs:
                    r.font.size, r.font.bold, r.font.color.rgb = Pt(14), True, _rgb("FFFFFF")
        for ri, row in enumerate(rows, start=1):
            for c, text in enumerate(row):
                cell = tbl.cell(ri, c)
                cell.text = text
                cell.fill.solid()
                cell.fill.fore_color.rgb = _rgb("F1F5F9" if ri % 2 else "FFFFFF")
                for para in cell.text_frame.paragraphs:
                    for r in para.runs:
                        r.font.size, r.font.color.rgb = Pt(13), _rgb("1E293B")


def build_pptx(title: str, slides: list, course_name: str = "", course_code: str = "", label: str = "") -> bytes:
    """A themed PowerPoint file: navy title slide, header band with the (optional) university logo, bulleted body that
    shrinks with the amount of text, and a footer with the course, the week and lecture, and the slide number. Slides are
    written exactly as stored (no AI, no rewriting); speaker notes go in the notes pane. `label` is e.g. "Week 1 · Lecture 1"."""
    from pptx import Presentation
    from pptx.util import Emu, Inches, Pt
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    W, H = prs.slide_width, prs.slide_height
    blank = prs.slide_layouts[6]
    footer_text = " · ".join(x for x in (course_name or course_code, label) if x)
    total = len(slides)
    logo = LOGO_PATH if LOGO_PATH.exists() else None

    def rect(sl, l, t, w, h, color):
        shp = sl.shapes.add_shape(MSO_SHAPE.RECTANGLE, l, t, w, h)
        shp.fill.solid()
        shp.fill.fore_color.rgb = _rgb(color)
        shp.line.fill.background()
        return shp

    for i, sl in enumerate(slides):
        bullets = [b for b in (sl.get("bullets") or []) if b]
        slide = prs.slides.add_slide(blank)
        if i == 0:  # title slide
            rect(slide, 0, 0, W, H, NAVY)
            rect(slide, Inches(0.9), Inches(3.55), Inches(1.6), Inches(0.09), AMBER)
            if logo:
                slide.shapes.add_picture(str(logo), Inches(0.9), Inches(0.6), height=Inches(1.1))
            _add_text(slide, Inches(0.9), Inches(1.9), Inches(11.5), Inches(1.6), sl.get("title") or title, 44, "FFFFFF", bold=True)
            if bullets:
                _bullets(slide, Inches(0.9), Inches(3.85), Inches(11.3), Inches(2.6), bullets, 22, "D6E2F0")
            _add_text(slide, Inches(0.9), Inches(6.65), Inches(11.5), Inches(0.5), footer_text, 14, "9FB6D0")
        else:
            rect(slide, 0, 0, W, Inches(1.25), NAVY)
            rect(slide, 0, Inches(1.25), W, Inches(0.06), AMBER)
            _add_text(slide, Inches(0.6), Inches(0.22), Inches(10.4) if logo else Inches(12.1), Inches(0.9), sl.get("title", ""), 32, "FFFFFF", bold=True)
            if logo:
                slide.shapes.add_picture(str(logo), W - Inches(1.9), Inches(0.12), height=Inches(1.0))
            diagram = sl.get("diagram") if isinstance(sl.get("diagram"), dict) else None
            if diagram:  # bullets on the left, the drawn diagram on the right (real shapes/tables, so it stays editable)
                _bullets(slide, Inches(0.8), Inches(1.7), Inches(5.9), Inches(5.0), bullets, min(_body_size(bullets), 22), "1E293B")
                _draw_diagram(slide, diagram, Inches(7.0), Inches(1.6), Inches(5.7), Inches(5.2))
            else:
                _bullets(slide, Inches(0.8), Inches(1.7), Inches(11.7), Inches(5.0), bullets, _body_size(bullets), "1E293B")
            rect(slide, Inches(0.6), Inches(6.95), W - Inches(1.2), Emu(12700), "CBD5E1")
            _add_text(slide, Inches(0.6), Inches(7.0), Inches(10), Inches(0.4), footer_text, 12, "64748B")
            _add_text(slide, W - Inches(2.1), Inches(7.0), Inches(1.5), Inches(0.4), f"{i + 1} / {total}", 12, "64748B", align=PP_ALIGN.RIGHT)
        note = (sl.get("speaker_notes") or "").strip()
        if sl.get("visual"):
            note = f"{note}\n\nSuggested visual (a hint for you, nothing was drawn): {sl['visual']}".strip()
        if note:
            slide.notes_slide.notes_text_frame.text = note
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _pptx_response(title: str, slides: list, course=None, label: str = "") -> Response:
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", title or "slides")[:80] or "slides"
    return Response(
        content=build_pptx(title or "Slides", slides, getattr(course, "name", "") or "", getattr(course, "code", "") or "", label),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition": f'attachment; filename="{name}.pptx"'},
    )


class SlidesBundleIn(BaseModel):
    ids: list[int]
    title: str = "Slides"


@router.post("/{course_id}/content/slides-pptx")
def export_slides_bundle(
    course_id: int,
    body: SlidesBundleIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_teacher),
):
    """One .pptx from several slide decks, in the order given: the decks are simply placed one after the other (no AI)."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)
    rows = {
        r.id: r for r in db.query(GeneratedContent).filter(
            GeneratedContent.course_id == course_id, GeneratedContent.id.in_(body.ids), GeneratedContent.content_type == "slides"
        ).all()
    }
    slides: list = []
    for i in body.ids:
        if i in rows:
            slides.extend(json.loads(rows[i].payload_json or "{}").get("slides") or [])
    if not slides:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Select at least one slide deck that has slides.")
    return _pptx_response(body.title, slides, course, body.title.replace("Day", "Lecture"))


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
    return _pptx_response(item.title or "Slides", slides, course, item.title.split(":", 1)[-1].strip().replace("Day", "Lecture") if "Week" in (item.title or "") else "")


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
