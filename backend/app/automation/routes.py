# Teacher-automation API (mounted under /api/automation): per-course settings, a manual "run now",
# and lecture-notes list/get/edit/approve/delete/download. Students only ever see Approved notes.
import json
import re
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.routes import get_current_teacher, get_current_user
from app.automation import service
from app.automation.docx_builder import build_lecture_notes_docx
from app.automation.schemas import (
    AutomationSettingsOut, AutomationSettingsUpdate, LectureNoteEdit, LectureNoteOut, LectureNoteReview,
)
from app.courses.access import assert_course_access
from app.database.connection import get_db
from app.database.models import Course, LectureNote, User

router = APIRouter(prefix="/automation", tags=["Teacher Automation"])


def _course_or_404(db: Session, course_id: int) -> Course:
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    return course


def _owned_course(db: Session, course_id: int, teacher: User) -> Course:
    course = _course_or_404(db, course_id)
    if course.teacher_id != teacher.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not the instructor of this course.")
    return course


def _note_out(n: LectureNote) -> LectureNoteOut:
    return LectureNoteOut(
        id=n.id, course_id=n.course_id, topic_name=n.topic_name, week_label=n.week_label, title=n.title,
        content=json.loads(n.content_json), status=n.status, grounded_excerpts=n.grounded_excerpts or 0,
        generated_by_ai=bool(n.generated_by_ai), reviewed_at=n.reviewed_at, created_at=n.created_at,
        updated_at=n.updated_at,
    )


def _note_or_404(db: Session, course_id: int, note_id: int) -> LectureNote:
    note = db.query(LectureNote).filter(LectureNote.id == note_id, LectureNote.course_id == course_id).first()
    if not note:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lecture notes not found")
    return note


def _is_student(user: User) -> bool:
    return user.role.lower() == "student"


@router.get("/course/{course_id}/settings", response_model=AutomationSettingsOut)
def get_course_settings(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    _owned_course(db, course_id, teacher)
    return service.serialize_settings(service.get_settings(db, course_id))


@router.put("/course/{course_id}/settings", response_model=AutomationSettingsOut)
def update_course_settings(
    course_id: int, body: AutomationSettingsUpdate,
    db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher),
):
    _owned_course(db, course_id, teacher)
    row = service.update_settings(db, course_id, body.auto_generate, body.content_types, body.days_ahead, body.lectures_per_week, body.auto_merge)
    return service.serialize_settings(row)


@router.post("/course/{course_id}/run")
def run_now(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """Runs the daily job for this course immediately (same code path as the scheduler). Blocking: it
    makes real model calls, so it can take a minute or more."""
    course = _owned_course(db, course_id, teacher)
    return service.run_course(db, course)


@router.get("/course/{course_id}/lessons")
def course_lessons(course_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The course as students see it: week by week, day by day, with only approved material and a plain summary of each."""
    from app.automation.merge import lessons
    course = _course_or_404(db, course_id)
    assert_course_access(db, course, user)
    return lessons(db, course_id, service.get_settings(db, course_id).lectures_per_week or 2)


@router.get("/course/{course_id}/lecture-notes", response_model=list[LectureNoteOut])
def list_notes(course_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    course = _course_or_404(db, course_id)
    assert_course_access(db, course, user)
    q = db.query(LectureNote).filter(LectureNote.course_id == course_id)
    if _is_student(user):
        q = q.filter(LectureNote.status == "Approved")
    return [_note_out(n) for n in q.order_by(LectureNote.created_at.desc(), LectureNote.id.desc()).all()]


@router.get("/course/{course_id}/lecture-notes/{note_id}", response_model=LectureNoteOut)
def get_note(course_id: int, note_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    course = _course_or_404(db, course_id)
    assert_course_access(db, course, user)
    note = _note_or_404(db, course_id, note_id)
    if _is_student(user) and note.status != "Approved":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="These notes have not been approved yet.")
    return _note_out(note)


@router.patch("/course/{course_id}/lecture-notes/{note_id}", response_model=LectureNoteOut)
def edit_note(
    course_id: int, note_id: int, body: LectureNoteEdit,
    db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher),
):
    _owned_course(db, course_id, teacher)
    note = _note_or_404(db, course_id, note_id)
    if body.title is not None:
        note.title = body.title
    if body.content is not None:
        note.content_json = json.dumps(body.content.model_dump())
    if body.title is not None or body.content is not None:
        note.generated_by_ai = False
    db.commit()
    db.refresh(note)
    return _note_out(note)


@router.post("/course/{course_id}/lecture-notes/{note_id}/review", response_model=LectureNoteOut)
def review_note(
    course_id: int, note_id: int, body: LectureNoteReview,
    db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher),
):
    """Approve (publishes to students and notifies them) or reject (hides) a set of notes."""
    course = _owned_course(db, course_id, teacher)
    note = _note_or_404(db, course_id, note_id)
    if body.approve and not (note.grounded_excerpts or 0):
        raise HTTPException(
            status_code=422,
            detail="These notes were generated without any course material behind them, so they can't be approved. "
                   "Upload and process lecture files for this course, then regenerate them.",
        )
    was_approved = note.status == "Approved"
    note.status = "Approved" if body.approve else "Rejected"
    note.reviewed_by_id = teacher.id
    note.reviewed_at = datetime.utcnow()
    db.commit()
    db.refresh(note)
    if body.approve and not was_approved:
        service.notify_students_of_notes(db, course, note)
    return _note_out(note)


@router.delete("/course/{course_id}/lecture-notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(course_id: int, note_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    _owned_course(db, course_id, teacher)
    db.delete(_note_or_404(db, course_id, note_id))
    db.commit()


@router.get("/course/{course_id}/lecture-notes/{note_id}/docx")
def download_note_docx(course_id: int, note_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Word download. Teachers can export any state; students only approved notes."""
    course = _course_or_404(db, course_id)
    assert_course_access(db, course, user)
    note = _note_or_404(db, course_id, note_id)
    if _is_student(user) and note.status != "Approved":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="These notes have not been approved yet.")
    teacher = db.query(User).filter(User.id == course.teacher_id).first()
    data = build_lecture_notes_docx(
        note.title, note.topic_name, note.week_label or "", json.loads(note.content_json),
        course.name, course.code or "", teacher.full_name if teacher else "",
    )
    safe = re.sub(r"[^A-Za-z0-9 _-]", "_", note.title).strip() or "Lecture Notes"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{safe}.docx"'},
    )


class MergeIn(BaseModel):
    heading: str
    week_label: Optional[str] = None
    topics: List[str]
    kinds: List[str] = ["slides", "notes", "flashcards", "guides"]
    decks: int = 1
    max_minutes: int = 60
    # How many to keep in the merged DAY in total (0 or missing = all): slides, flashcards, key_points, questions.
    limits: dict = {}


@router.get("/course/{course_id}/days")
def list_days(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """The schedule split into teaching days (Week 1 - Day 1, ...), each with its topics in order."""
    from app.automation.merge import schedule_days
    _owned_course(db, course_id, teacher)
    return schedule_days(db, course_id, service.get_settings(db, course_id).lectures_per_week or 2)


def _lim(body: "MergeIn", key: str) -> int:
    try:
        return max(0, min(int(body.limits.get(key) or 0), 200))
    except (TypeError, ValueError):
        return 0


@router.post("/course/{course_id}/merge-day")
def merge_day(course_id: int, body: MergeIn, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """Joins a day's generated slides and/or lecture notes into one item each, with no AI call. Sources stay as they are."""
    from app.automation.merge import merge_slides, merge_notes, merge_flashcards, merge_study_guides
    course = _owned_course(db, course_id, teacher)
    out = {"slides": [], "notes": None, "flashcards": None, "guides": None}
    if "slides" in body.kinds:
        out["slides"] = merge_slides(db, course, teacher.id, body.heading, body.topics, max(1, body.decks), _lim(body, "slides"))
    if "notes" in body.kinds:
        out["notes"] = merge_notes(db, course, teacher.id, body.heading, body.week_label, body.topics, max(10, min(body.max_minutes, 240)), _lim(body, "key_points"), _lim(body, "questions"))
    if "flashcards" in body.kinds:
        out["flashcards"] = merge_flashcards(db, course, teacher.id, body.heading, body.topics, _lim(body, "flashcards"))
    if "guides" in body.kinds:
        out["guides"] = merge_study_guides(db, course, teacher.id, body.heading, body.topics, _lim(body, "key_points"))
    if not (out["slides"] or out["notes"] or out["flashcards"] or out["guides"]):
        raise HTTPException(status_code=400, detail="There is nothing for this day to merge yet.")
    return out
