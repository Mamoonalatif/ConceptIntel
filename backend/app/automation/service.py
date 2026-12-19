"""Teacher-automation pipeline: the daily job that prepares material for the topics the
schedule says are being taught, plus the reminders around it.

Idempotent by construction - a topic that already has an item of a given type (in any
review state) is skipped - so the job can be re-run, run twice, or run from two
processes without creating duplicates or double-spending the generation quota.
Everything is created in the pending/review state; nothing reaches students until the
teacher approves it.
"""
import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.automation.lecture_notes import generate_lecture_notes
from app.content_generation import service as generation_service
from app.content_processing.pipeline_service import get_course_outline_text
from app.core import quota
from app.database.models import (
    CLO, Assignment, Course, CourseAutomationSettings, CourseSchedule, GeneratedContent, LectureNote, Notification,
)
from app.notifications.service import create_notification, notify_course_students
from app.notifications.types import NotificationType
from app.rag.retrieval import format_excerpts, retrieve_or_raise, GroundingError
from app.schedule import service as schedule_service

logger = logging.getLogger("conceptintel.automation")

ALLOWED_TYPES = ("study_guide", "quiz", "lecture_notes", "slides", "flashcard")
DEFAULT_TYPES = ["study_guide", "lecture_notes"]
MAX_DAYS_AHEAD = 14


# ── settings ────────────────────────────────────────────────────────────────

def get_settings(db: Session, course_id: int) -> CourseAutomationSettings:
    """Returns the course's settings row, creating it with defaults on first use."""
    row = db.query(CourseAutomationSettings).filter(CourseAutomationSettings.course_id == course_id).first()
    if row is None:
        row = CourseAutomationSettings(
            course_id=course_id, auto_generate=True, content_types_json=json.dumps(DEFAULT_TYPES), days_ahead=0,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def serialize_settings(row: CourseAutomationSettings) -> Dict[str, Any]:
    try:
        types = json.loads(row.content_types_json or "[]")
    except (json.JSONDecodeError, TypeError):
        types = list(DEFAULT_TYPES)
    try:
        summary = json.loads(row.last_run_summary_json) if row.last_run_summary_json else None
    except (json.JSONDecodeError, TypeError):
        summary = None
    return {
        "course_id": row.course_id,
        "auto_generate": bool(row.auto_generate),
        "content_types": types,
        "days_ahead": row.days_ahead or 0,
        "lectures_per_week": row.lectures_per_week or 2,
        "auto_merge": bool(row.auto_merge),
        "last_run_at": row.last_run_at,
        "last_run_summary": summary,
    }


def update_settings(db: Session, course_id: int, auto_generate: Optional[bool],
                    content_types: Optional[List[str]], days_ahead: Optional[int],
                    lectures_per_week: Optional[int] = None, auto_merge: Optional[bool] = None) -> CourseAutomationSettings:
    row = get_settings(db, course_id)
    if auto_generate is not None:
        row.auto_generate = auto_generate
    if content_types is not None:
        bad = [t for t in content_types if t not in ALLOWED_TYPES]
        if bad:
            raise HTTPException(status_code=400, detail=f"Unknown content type(s): {', '.join(bad)}")
        row.content_types_json = json.dumps(list(dict.fromkeys(content_types)))
    if days_ahead is not None:
        if not 0 <= days_ahead <= MAX_DAYS_AHEAD:
            raise HTTPException(status_code=400, detail=f"days_ahead must be between 0 and {MAX_DAYS_AHEAD}.")
        row.days_ahead = days_ahead
    if lectures_per_week is not None:
        if not 1 <= lectures_per_week <= 7:
            raise HTTPException(status_code=400, detail="lectures_per_week must be between 1 and 7.")
        row.lectures_per_week = lectures_per_week
    if auto_merge is not None:
        row.auto_merge = auto_merge
    db.commit()
    db.refresh(row)
    return row


# ── helpers ─────────────────────────────────────────────────────────────────

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80] or "topic"


def topics_for_window(db: Session, course_id: int, today: date, days_ahead: int) -> List[Dict[str, str]]:
    """Unique (topic, week_label) pairs the schedule covers from `today` through today+days_ahead."""
    seen: Dict[str, Dict[str, str]] = {}
    for offset in range(days_ahead + 1):
        info = schedule_service.get_today_topics(db, course_id, today + timedelta(days=offset))
        if not info:
            continue
        for name in info["topics"]:
            name = (name or "").strip()
            if name and name.lower() not in seen:
                seen[name.lower()] = {"topic": name, "week_label": info.get("week_label") or ""}
    return list(seen.values())


def _has_notes(db: Session, course_id: int, topic: str) -> bool:
    return db.query(LectureNote.id).filter(
        LectureNote.course_id == course_id, func.lower(LectureNote.topic_name) == topic.lower()
    ).first() is not None


def _has_content(db: Session, course_id: int, topic: str, kind: str) -> bool:
    types = ("quiz", "mcq") if kind == "quiz" else (kind,)
    return db.query(GeneratedContent.id).filter(
        GeneratedContent.course_id == course_id,
        func.lower(GeneratedContent.concept_name) == topic.lower(),
        GeneratedContent.content_type.in_(types),
    ).first() is not None


def _resolve_concept(catalog_id: Optional[int], topic: str, graph_cache: Dict[str, Any]) -> Dict[str, str]:
    """Best-effort match of a schedule topic to a concept in the Neo4j graph (same name,
    case-insensitive). Falls back to a synthetic id so generation never depends on Neo4j
    being up - the schedule is shallow topic names, not graph concepts."""
    if catalog_id and "nodes" not in graph_cache:
        try:
            from app.knowledge_graph.services import neo4j_service
            graph_cache["nodes"] = neo4j_service.get_catalog_graph(catalog_id).get("nodes", [])
        except Exception as e:  # noqa: BLE001
            logger.info("Concept graph unavailable for catalog %s, using topic names only: %s", catalog_id, e)
            graph_cache["nodes"] = []
    for n in graph_cache.get("nodes", []):
        if (n.get("name") or "").strip().lower() == topic.lower():
            return {"id": n["id"], "description": n.get("description") or ""}
    return {"id": f"schedule-topic:{_slug(topic)}", "description": ""}


class _QuotaExhausted(Exception):
    pass


def _spend_quota(db: Session, teacher_id: int) -> None:
    """Counts one generation against the teacher's daily cap (same cap as manual generation)."""
    try:
        quota.check_and_increment(db, teacher_id)
        db.commit()
    except HTTPException as e:
        db.rollback()
        if e.status_code == 429:
            raise _QuotaExhausted() from e
        raise


# ── per-course run ──────────────────────────────────────────────────────────

def run_course(db: Session, course: Course, today: Optional[date] = None, notify: bool = True) -> Dict[str, Any]:
    """Prepares pending material for the course's upcoming topics. Returns a summary:
    {created: [{type, topic, id}], skipped, errors, quota_exhausted, topics}."""
    today = today or date.today()
    cfg = get_settings(db, course.id)
    summary: Dict[str, Any] = {"created": [], "skipped": 0, "errors": [], "quota_exhausted": False, "topics": []}
    if not cfg.auto_generate:
        summary["disabled"] = True
        return summary

    types = [t for t in serialize_settings(cfg)["content_types"] if t in ALLOWED_TYPES]
    topics = topics_for_window(db, course.id, today, cfg.days_ahead or 0)
    summary["topics"] = [t["topic"] for t in topics]

    clos: List[Dict[str, str]] = []
    outline = ""
    if topics:
        if course.catalog_id:
            clos = [{"code": c.code, "title": c.title, "description": c.description or ""}
                    for c in db.query(CLO).filter(CLO.catalog_id == course.catalog_id).order_by(CLO.code.asc()).all()]
        try:
            outline = get_course_outline_text(db, course.id)
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not load outline for course %s: %s", course.id, e)

    graph_cache: Dict[str, Any] = {}
    try:
        for t in topics:
            topic = t["topic"]
            # GeneratedContent needs a catalog; lecture notes do not.
            applicable = [k for k in types if k == "lecture_notes" or course.catalog_id]
            todo = [k for k in applicable
                    if not (_has_notes(db, course.id, topic) if k == "lecture_notes"
                            else _has_content(db, course.id, topic, k))]
            summary["skipped"] += len(applicable) - len(todo)
            if not todo:
                continue
            concept = _resolve_concept(course.catalog_id, topic, graph_cache)
            try:
                hits = retrieve_or_raise(db, course.id, topic, concept["description"])
                excerpts, hit_count = format_excerpts(hits), len(hits)
            except GroundingError as e:
                # Grounded or nothing: the automation never writes a week's content from general knowledge.
                logger.info("Skipping '%s' in course %s - no course material to ground it (%s).", topic, course.id, e.message)
                summary["skipped"] += len(todo)
                summary.setdefault("ungrounded_topics", []).append(topic)
                continue

            for kind in todo:
                try:
                    _spend_quota(db, course.teacher_id)
                    item_id = _create_item(db, course, kind, topic, t["week_label"], concept, excerpts, hit_count,
                                           clos, outline)
                    summary["created"].append({"type": kind, "topic": topic, "id": item_id})
                except _QuotaExhausted:
                    summary["quota_exhausted"] = True
                    raise
                except Exception as e:  # noqa: BLE001 - one failed item must not stop the rest
                    db.rollback()
                    logger.warning("Auto-generation of %s for '%s' failed: %s", kind, topic, e)
                    summary["errors"].append(f"{kind} for '{topic}': {e}"[:300])
    except _QuotaExhausted:
        logger.info("Daily generation quota reached for teacher %s; stopping course %s", course.teacher_id, course.id)

    if cfg.auto_merge:
        try:
            from app.automation.merge import auto_merge_days
            summary["merged"] = auto_merge_days(db, course, cfg.lectures_per_week or 2)
        except Exception as e:  # noqa: BLE001 - merging is a convenience; never fail the run for it
            logger.warning("Auto-merge failed for course %s: %s", course.id, e)
    cfg.last_run_at = datetime.utcnow()
    cfg.last_run_summary_json = json.dumps(
        {k: summary[k] for k in ("created", "skipped", "errors", "quota_exhausted", "topics")}
    )
    db.commit()

    if notify:
        _notify_teacher(db, course, summary)
        maybe_remind_assignment(db, course, today)
    return summary


def _create_item(db, course, kind, topic, week_label, concept, excerpts, hit_count, clos, outline) -> int:
    """Generates and stores ONE pending item through the grounded generators; returns its id."""
    if kind == "lecture_notes":
        data = generate_lecture_notes(topic, course.name, clos, rag_context=excerpts, course_outline=outline)
        note = LectureNote(
            course_id=course.id, topic_name=topic, week_label=week_label, title=f"Lecture Notes: {topic}",
            content_json=json.dumps(data), grounded_excerpts=hit_count, generated_by_ai=True,
            status="PendingReview", created_by_teacher_id=course.teacher_id,
        )
        db.add(note)
        db.commit()
        return note.id

    shared = dict(difficulty="Medium", rag_context=excerpts, course_outline=outline, language="English")
    if kind == "study_guide":
        payload = generation_service.generate_study_guide(topic, concept["description"], **shared)
        title, ctype = f"Study Guide: {topic}", "study_guide"
    elif kind == "slides":
        payload = generation_service.generate_slides(topic, concept["description"], 8, **shared)
        title, ctype = f"Slides: {topic}", "slides"
    elif kind == "flashcard":
        payload = generation_service.generate_flashcards(topic, concept["description"], 8, **shared)
        title, ctype = f"Flashcards: {topic}", "flashcard"
    else:
        payload = generation_service.generate_mcq(topic, concept["description"], 5, **shared)
        title, ctype = f"Quiz: {topic}", "quiz"
    item = GeneratedContent(
        course_id=course.id, catalog_id=course.catalog_id, concept_node_id=concept["id"], concept_name=topic,
        content_type=ctype, title=title, payload_json=json.dumps(payload), difficulty="Medium",
        grounded_excerpts=hit_count, language="English", created_by_teacher_id=course.teacher_id,
        status="PendingReview",
    )
    db.add(item)
    db.commit()
    return item.id


# ── notifications ───────────────────────────────────────────────────────────

def _notify_teacher(db: Session, course: Course, summary: Dict[str, Any]) -> None:
    created = summary["created"]
    if not created:
        return
    topics = sorted({c["topic"] for c in created})
    try:
        create_notification(
            db, course.teacher_id, NotificationType.AUTOMATION_CONTENT_READY,
            title=f"Today's material for {course.name} is ready to review",
            message=(f"{len(created)} item(s) were prepared for: {', '.join(topics)[:200]}. "
                     "Review and approve them to publish to students."),
            link=f"/content-studio?course={course.id}&tab=notes",
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not notify teacher %s: %s", course.teacher_id, e)


def _week_bounds(today: date):
    start = today - timedelta(days=today.weekday())
    return datetime.combine(start, datetime.min.time()), datetime.combine(start + timedelta(days=7), datetime.min.time())


def week_has_assessment(db: Session, course_id: int, today: date) -> bool:
    """True if an assignment was posted or is due this week, or a quiz was approved this week."""
    start, end = _week_bounds(today)
    if db.query(Assignment.id).filter(
        Assignment.course_id == course_id,
        ((Assignment.created_at >= start) & (Assignment.created_at < end))
        | ((Assignment.due_date >= start) & (Assignment.due_date < end)),
    ).first():
        return True
    return db.query(GeneratedContent.id).filter(
        GeneratedContent.course_id == course_id, GeneratedContent.content_type.in_(("quiz", "mcq")),
        GeneratedContent.status == "Approved", GeneratedContent.reviewed_at >= start,
        GeneratedContent.reviewed_at < end,
    ).first() is not None


def maybe_remind_assignment(db: Session, course: Course, today: Optional[date] = None) -> bool:
    """Reminds the teacher (at most once per week per course) when the schedule is active this
    week but no assignment or quiz has been posted. Returns True if a reminder was sent."""
    today = today or date.today()
    if not schedule_service.get_today_topics(db, course.id, today):
        return False
    if week_has_assessment(db, course.id, today):
        return False
    start, _ = _week_bounds(today)
    link = f"/course/{course.id}?tab=classwork"
    already = db.query(Notification.id).filter(
        Notification.user_id == course.teacher_id, Notification.type == NotificationType.ASSIGNMENT_REMINDER,
        Notification.link == link, Notification.created_at >= start,
    ).first()
    if already:
        return False
    try:
        create_notification(
            db, course.teacher_id, NotificationType.ASSIGNMENT_REMINDER,
            title=f"No assignment or quiz this week in {course.name}",
            message="Nothing has been posted for students to complete this week. Post an assignment or approve a quiz.",
            link=link,
        )
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not send assignment reminder for course %s: %s", course.id, e)
        return False


# ── the daily job ───────────────────────────────────────────────────────────

def run_daily_job(db: Session, today: Optional[date] = None) -> Dict[int, Dict[str, Any]]:
    """Runs run_course for every course that has a schedule. One course's failure never stops the others."""
    results: Dict[int, Dict[str, Any]] = {}
    course_ids = [cid for (cid,) in db.query(CourseSchedule.course_id).all()]
    for cid in course_ids:
        course = db.query(Course).filter(Course.id == cid).first()
        if not course or not course.teacher_id:
            continue
        try:
            results[cid] = run_course(db, course, today)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            logger.exception("Automation failed for course %s", cid)
            results[cid] = {"errors": [str(e)[:300]], "created": []}
    return results


# ── approval -> students ────────────────────────────────────────────────────

def notify_students_of_notes(db: Session, course: Course, note: LectureNote) -> None:
    """Tells enrolled students (existing NEW_COURSE_CONTENT type) that approved lecture notes are available."""
    try:
        notify_course_students(
            db, course.id, NotificationType.NEW_COURSE_CONTENT,
            title=f"New lecture notes: {note.topic_name}",
            message=f"'{note.title}' is now available in {course.name}.",
            link=f"/content-studio?course={course.id}&tab=notes",
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to notify students of lecture notes: %s", e)
