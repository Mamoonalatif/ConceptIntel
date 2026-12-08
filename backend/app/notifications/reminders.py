# Upcoming-event reminders: 24h and 1h before a meeting, an exam opening, or an assignment due date.
# A small polling loop (started from the app startup hook) asks run_reminder_pass() every
# REMINDER_POLL_SECONDS. De-duplication is the ReminderSent unique key, so a reminder is sent
# once per (user, event, window, event time) even with several processes or after a restart.
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Iterable, List, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.models import (
    Assignment, AssignmentSubmission, ConceptMastery, Course, Enrollment, Exam, Meeting, ReminderSent,
)
from app.notifications.service import create_notification
from app.notifications.types import NotificationType

logger = logging.getLogger("conceptintel")

POLL_SECONDS = 60
_started = False
_start_lock = threading.Lock()


def window_for(remaining: timedelta) -> Optional[str]:
    """Which reminder window applies now. Only the closest one: an event created 30
    minutes out gets the 1h reminder, not a pointless "24h" one."""
    if remaining <= timedelta(0):
        return None
    if remaining <= timedelta(hours=1):
        return "1h"
    if remaining <= timedelta(hours=24):
        return "24h"
    return None


def _claim(db: Session, user_id: int, kind: str, ref_id: int, window: str, event_at: datetime) -> bool:
    """Records the reminder as sent. False if it already was (the unique key decides)."""
    exists = db.query(ReminderSent.id).filter(
        ReminderSent.user_id == user_id, ReminderSent.kind == kind, ReminderSent.ref_id == ref_id,
        ReminderSent.window == window, ReminderSent.event_at == event_at,
    ).first()
    if exists:
        return False
    try:
        db.add(ReminderSent(user_id=user_id, kind=kind, ref_id=ref_id, window=window, event_at=event_at))
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def _student_ids(db: Session, course_id: int) -> List[int]:
    return [r[0] for r in db.query(Enrollment.student_id).filter(
        Enrollment.course_id == course_id, Enrollment.status == "Active").all()]


def _send(db: Session, now: datetime, user_ids: Iterable[int], kind: str, ref_id: int,
          event_at: datetime, label: str, title: str, course_name: str, link: str) -> int:
    window = window_for(event_at - now)
    if window is None:
        return 0
    when = "in about 1 hour" if window == "1h" else "within 24 hours"
    sent = 0
    for uid in user_ids:
        if not _claim(db, uid, kind, ref_id, window, event_at):
            continue
        try:
            create_notification(
                db, uid, NotificationType.EVENT_REMINDER,
                f"Reminder: {label} {when}",
                f"{title} ({course_name}) - {event_at.strftime('%a %d %b, %H:%M')}.",
                link=link,
            )
            sent += 1
        except Exception as e:  # a notification failure must not stop the pass
            logger.warning(f"Reminder notification failed for user {uid}: {e}")
            db.rollback()
    return sent


# Spaced repetition: a concept the student is weak on is revisited 1, 3 and 7 days after their
# last mastery update (new evidence restarts the schedule, because ReminderSent is keyed on that time).
REVIEW_STAGES = (("d1", 1), ("d3", 3), ("d7", 7))
REVIEW_WEAK_BELOW = 65.0


def due_review_stage(last_updated: datetime, now: datetime) -> Optional[str]:
    """The latest stage that has come due and is still fresh (within 2 days of its due time)."""
    chosen = None
    for name, days in REVIEW_STAGES:
        due = last_updated + timedelta(days=days)
        if due <= now < due + timedelta(days=2):
            chosen = name
    return chosen


def run_review_pass(db: Session, now: datetime) -> int:
    sent = 0
    rows = (
        db.query(ConceptMastery, Course).join(Course, ConceptMastery.course_id == Course.id)
        .filter(ConceptMastery.mastery_score < REVIEW_WEAK_BELOW, ConceptMastery.evidence_count > 0,
                ConceptMastery.last_updated.isnot(None),
                ConceptMastery.last_updated > now - timedelta(days=10)).all()
    )
    for cm, course in rows:
        stage = due_review_stage(cm.last_updated, now)
        if stage is None:
            continue
        active = db.query(Enrollment.id).filter(
            Enrollment.course_id == course.id, Enrollment.student_id == cm.student_id,
            Enrollment.status == "Active").first()
        if not active or not _claim(db, cm.student_id, "review", cm.id, stage, cm.last_updated):
            continue
        try:
            create_notification(
                db, cm.student_id, NotificationType.EVENT_REMINDER,
                f"Time to review: {cm.concept_name}",
                f"A quick revision keeps it fresh - your score is {cm.mastery_score:.0f}/100 ({course.name}).",
                link=f"/course/{course.id}",
            )
            sent += 1
        except Exception as e:
            logger.warning(f"Review reminder failed for user {cm.student_id}: {e}")
            db.rollback()
    return sent


def run_reminder_pass(db: Session, now: Optional[datetime] = None) -> int:
    """Sends every reminder that is due now. Returns how many notifications were created.
    Meetings and published exams remind the course's students and its teacher; assignment
    due dates remind only the students who have not submitted yet."""
    now = now or datetime.utcnow()
    horizon = now + timedelta(hours=24)
    sent = 0

    meetings: List[Tuple[Meeting, Course]] = (
        db.query(Meeting, Course).join(Course, Meeting.course_id == Course.id)
        .filter(Meeting.scheduled_at > now, Meeting.scheduled_at <= horizon).all()
    )
    for m, course in meetings:
        recipients = set(_student_ids(db, course.id)) | {course.teacher_id}
        sent += _send(db, now, recipients, "meeting", m.id, m.scheduled_at, "live session",
                      m.title, course.name, f"/course/{course.id}")

    exams = (
        db.query(Exam, Course).join(Course, Exam.course_id == Course.id)
        .filter(Exam.status == "Published", Exam.opens_at.isnot(None),
                Exam.opens_at > now, Exam.opens_at <= horizon).all()
    )
    for e, course in exams:
        recipients = set(_student_ids(db, course.id)) | {course.teacher_id}
        sent += _send(db, now, recipients, "exam", e.id, e.opens_at, "exam opens",
                      e.title, course.name, f"/course/{course.id}")

    assignments = (
        db.query(Assignment, Course).join(Course, Assignment.course_id == Course.id)
        .filter(Assignment.due_date.isnot(None), Assignment.due_date > now, Assignment.due_date <= horizon).all()
    )
    for a, course in assignments:
        submitted = {r[0] for r in db.query(AssignmentSubmission.student_id)
                     .filter(AssignmentSubmission.assignment_id == a.id).all()}
        pending = [s for s in _student_ids(db, course.id) if s not in submitted]
        sent += _send(db, now, pending, "assignment", a.id, a.due_date, "assignment due",
                      a.title, course.name, f"/course/{course.id}")
    sent += run_review_pass(db, now)
    return sent


def _loop() -> None:
    from app.database.connection import SessionLocal
    while True:
        db = SessionLocal()
        try:
            n = run_reminder_pass(db)
            if n:
                logger.info(f"Sent {n} event reminder(s).")
        except Exception as e:
            logger.warning(f"Reminder pass failed: {e}")
        finally:
            db.close()
        time.sleep(POLL_SECONDS)


def start_reminder_loop() -> bool:
    """Starts the polling thread once per process. Returns False if it was already
    running or is disabled (tests). Under `uvicorn --reload` only the worker process
    runs the app, and a second start in the same process is refused by the flag; other
    processes are harmless because ReminderSent's unique key de-duplicates."""
    global _started
    import os, sys
    if os.getenv("REMINDERS_ENABLED", "1") == "0" or "pytest" in sys.modules:
        return False
    with _start_lock:
        if _started:
            return False
        _started = True
    threading.Thread(target=_loop, name="event-reminders", daemon=True).start()
    return True
