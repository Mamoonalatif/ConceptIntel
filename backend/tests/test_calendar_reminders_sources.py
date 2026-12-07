# Tests for: calendar event types (exam/live quiz/schedule topic), 24h/1h reminders sent once, and
# the weak-concept -> lecture source helpers.
import json
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database.connection import Base, get_db
from app.database.models import (
    Assignment, Course, CourseSchedule, Enrollment, Exam, LiveQuizSession, Meeting,
    Notification, ScheduleSession, User,
)
from app.auth.utils import hash_password, create_access_token
from app.notifications.reminders import run_reminder_pass, window_for
from app.rag.sources import find_concept_sources, make_excerpt, make_label, merge_sources

engine = create_engine("sqlite:///./test_cal.db", connect_args={"check_same_thread": False})
Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _override():
    db = Session()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def world(monkeypatch):
    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override
    # Reminder emails are fire-and-forget threads; keep tests offline.
    monkeypatch.setattr("app.notifications.service._dispatch_email_async", lambda *a, **k: None)
    Base.metadata.create_all(bind=engine)
    db = Session()
    teacher = User(email="t@x.com", hashed_password=hash_password("p"), full_name="T", role="teacher", is_verified=True)
    student = User(email="s@x.com", hashed_password=hash_password("p"), full_name="S", role="student", is_verified=True)
    db.add_all([teacher, student]); db.commit()
    course = Course(name="PF101", code="PF101", semester="F26", enrollment_code="ABC123", status="Open",
                    teacher_id=teacher.id, start_date=date.today())
    db.add(course); db.commit()
    db.add(Enrollment(student_id=student.id, course_id=course.id, status="Active")); db.commit()
    ctx = {"db": db, "teacher": teacher, "student": student, "course": course}
    yield ctx
    db.close()
    Base.metadata.drop_all(bind=engine)
    if previous is not None:
        app.dependency_overrides[get_db] = previous  # other test modules install their own at import time
    else:
        app.dependency_overrides.pop(get_db, None)


def _auth(user):
    tok = create_access_token({"sub": user.email, "role": user.role, "user_id": user.id})
    return {"Authorization": f"Bearer {tok}"}


def _events(user):
    r = TestClient(app).get("/api/calendar/me", headers=_auth(user))
    assert r.status_code == 200, r.text
    return r.json()


def test_calendar_has_new_event_types_and_hides_draft_exam_from_students(world):
    db, course, teacher, student = world["db"], world["course"], world["teacher"], world["student"]
    now = datetime.utcnow()
    db.add_all([
        Meeting(course_id=course.id, teacher_id=teacher.id, title="Lecture 1", meeting_link="http://m",
                scheduled_at=now + timedelta(days=1), duration_minutes=60),
        Assignment(course_id=course.id, teacher_id=teacher.id, title="A1", due_date=now + timedelta(days=2), points=10),
        Exam(course_id=course.id, title="Midterm", status="Published", created_by_id=teacher.id,
             opens_at=now + timedelta(days=3), closes_at=now + timedelta(days=3, hours=2)),
        Exam(course_id=course.id, title="Draft exam", status="Draft", created_by_id=teacher.id,
             opens_at=now + timedelta(days=4)),
        LiveQuizSession(course_id=course.id, host_id=teacher.id, access_code="ZZ9", title="Quick quiz", status="waiting"),
    ])
    sched = CourseSchedule(course_id=course.id, status="Approved")
    db.add(sched); db.commit()
    db.add(ScheduleSession(schedule_id=sched.id, order_index=1, week_label="Week 2", title="Loops",
                           topics_json=json.dumps(["for", "while"])))
    db.commit()

    teacher_events = {(e["type"], e["title"]): e for e in _events(teacher)}
    assert {t for t, _ in teacher_events} == {"meeting", "assignment", "exam", "live_quiz", "schedule_topic"}
    midterm = teacher_events[("exam", "Midterm")]
    assert midterm["end_date"] is not None and midterm["visible_to_students"] is True
    assert teacher_events[("exam", "Draft exam")]["visible_to_students"] is False
    assert teacher_events[("schedule_topic", "Loops")]["topics"] == ["for", "while"]

    student_titles = {(e["type"], e["title"]) for e in _events(student)}
    assert ("exam", "Midterm") in student_titles
    assert ("exam", "Draft exam") not in student_titles
    assert ("live_quiz", "Quick quiz") in student_titles
    assert ("schedule_topic", "Loops") in student_titles


def test_window_for():
    assert window_for(timedelta(hours=30)) is None
    assert window_for(timedelta(hours=23)) == "24h"
    assert window_for(timedelta(minutes=30)) == "1h"
    assert window_for(timedelta(minutes=-1)) is None


def test_reminders_are_sent_once_per_window_and_skip_submitted(world):
    db, course, teacher, student = world["db"], world["course"], world["teacher"], world["student"]
    now = datetime.utcnow()
    db.add(Meeting(course_id=course.id, teacher_id=teacher.id, title="Live", meeting_link="http://m",
                   scheduled_at=now + timedelta(hours=10)))
    db.commit()

    first = run_reminder_pass(db, now)
    assert first == 2                       # the student and the teacher
    assert run_reminder_pass(db, now) == 0  # same window again: de-duplicated
    assert db.query(Notification).filter(Notification.type == "event_reminder").count() == 2

    # Closer to the start, the 1h window fires once more, and only once.
    later = now + timedelta(hours=9, minutes=30)
    assert run_reminder_pass(db, later) == 2
    assert run_reminder_pass(db, later) == 0

    # A rescheduled meeting is a different event time, so it reminds again.
    m = db.query(Meeting).first()
    m.scheduled_at = later + timedelta(hours=5)
    db.commit()
    assert run_reminder_pass(db, later) == 2


def test_source_helpers():
    assert make_label("PF_CH01.pdf", 2, None) == "PF_CH01.pdf, Chapter 2"
    assert make_label("PF_CH01.pdf", None, 14) == "PF_CH01.pdf, p. 14"
    ex = make_excerpt("x" * 300 + " recursion is when a function calls itself " + "y" * 300, "recursion")
    assert "recursion" in ex and len(ex) < 260

    merged = merge_sources(
        [{"file_id": 1, "filename": "a.pdf", "page_number": 4, "excerpt": "e1"},
         {"file_id": 2, "filename": "b.pdf", "page_number": 1, "excerpt": "e2"}],
        [{"file_id": 2, "filename": "b.pdf", "chapter_number": 2, "chapter_title": "Loops", "excerpt": ""}],
    )
    assert [m["filename"] for m in merged] == ["b.pdf", "a.pdf"]   # chunk + chapter match ranks first
    assert merged[0]["label"] == "b.pdf, Chapter 2, p. 1"
    assert merged[0]["url"] == "/files/2"


def test_find_concept_sources_without_files_is_empty(world):
    out = find_concept_sources(world["db"], world["course"], [("n1", "Recursion")])
    assert out == {"n1": []}
