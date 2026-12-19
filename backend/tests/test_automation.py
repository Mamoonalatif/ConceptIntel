"""Teacher-automation pipeline tests: daily job, idempotency, settings, quota, reminders,
lecture-notes API (teacher vs student visibility), Word export. In-memory SQLite, AI mocked."""
import io
import json
from datetime import date, datetime, timedelta

import pytest
from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.routes import get_current_user
from app.automation import service
from app.automation.routes import router
from app.database.connection import Base, get_db
from app.database.models import (
    CLO, Assignment, Course, CourseAutomationSettings, CourseCatalog, CourseSchedule, DailyGenerationUsage,
    Enrollment, GeneratedContent, LectureNote, Notification, NotificationPreference, ScheduleSession, UploadedFile,
    User,
)

TABLES = [m.__table__ for m in (
    User, CourseCatalog, Course, UploadedFile, CourseSchedule, ScheduleSession, CLO, GeneratedContent, LectureNote,
    CourseAutomationSettings, Notification, NotificationPreference, Enrollment, DailyGenerationUsage, Assignment,
)]

NOTES = {
    "key_points": ["a", "b", "c", "d"], "clo_codes": ["CLO1"],
    "activity": {"title": "Pair trace", "description": "Trace a loop.", "duration_minutes": 10},
    "questions": [f"q{i}" for i in range(6)],
}


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=TABLES)
    s = sessionmaker(bind=engine)()
    teacher = User(email="t@x.com", hashed_password="x", full_name="Teach", role="teacher")
    student = User(email="s@x.com", hashed_password="x", full_name="Stu", role="student")
    catalog = CourseCatalog(name="PF", code="PF101")
    s.add_all([teacher, student, catalog])
    s.commit()
    course = Course(name="PF101", code="PF101", semester="F26", enrollment_code="E1", status="Open",
                    teacher_id=teacher.id, catalog_id=catalog.id, start_date=date.today() - timedelta(days=1))
    s.add(course)
    s.commit()
    s.add(CLO(catalog_id=catalog.id, code="CLO1", title="Loops", created_by_id=teacher.id))
    s.add(Enrollment(student_id=student.id, course_id=course.id, status="Active"))
    sched = CourseSchedule(course_id=course.id, status="Approved")
    s.add(sched)
    s.commit()
    s.add_all([
        ScheduleSession(schedule_id=sched.id, order_index=0, week_label="Week 1", title="Loops",
                        topics_json=json.dumps(["For loops", "While loops"])),
        ScheduleSession(schedule_id=sched.id, order_index=1, week_label="Week 2", title="Arrays",
                        topics_json=json.dumps(["Arrays"])),
    ])
    s.commit()
    yield s
    s.close()


@pytest.fixture(autouse=True)
def mock_ai(monkeypatch):
    calls = {"notes": 0, "guide": 0, "mcq": 0}
    monkeypatch.setattr("app.notifications.service._dispatch_email_async", lambda *a, **k: None)
    monkeypatch.setattr(service, "retrieve_or_raise", lambda *a, **k: [{"chunk_id": 1}])
    monkeypatch.setattr(service, "format_excerpts", lambda hits: "excerpt")
    monkeypatch.setattr(service, "get_course_outline_text", lambda *a, **k: "outline")
    monkeypatch.setattr(service, "_resolve_concept", lambda cat, topic, cache: {"id": f"t:{topic}", "description": ""})

    def notes(*a, **k):
        calls["notes"] += 1
        return dict(NOTES)

    def guide(*a, **k):
        calls["guide"] += 1
        return {"summary": "s", "key_points": ["k"]}

    def mcq(*a, **k):
        calls["mcq"] += 1
        return {"questions": []}

    monkeypatch.setattr(service, "generate_lecture_notes", notes)
    monkeypatch.setattr(service.generation_service, "generate_study_guide", guide)
    monkeypatch.setattr(service.generation_service, "generate_mcq", mcq)
    monkeypatch.setattr("app.core.quota.settings.DAILY_GENERATION_LIMIT", 40)
    return calls


def _course(db):
    return db.query(Course).first()


def test_daily_job_creates_pending_items_for_todays_topics(db, mock_ai):
    results = service.run_daily_job(db)
    created = results[1]["created"]
    # 2 topics this week x (study_guide + lecture_notes)
    assert len(created) == 4
    assert db.query(LectureNote).filter_by(status="PendingReview").count() == 2
    guides = db.query(GeneratedContent).filter_by(content_type="study_guide").all()
    assert len(guides) == 2 and all(g.status == "PendingReview" for g in guides)
    # Quota counted once per generation, against the teacher
    assert db.query(DailyGenerationUsage).first().count == 4
    # Teacher was told it is ready to review
    n = db.query(Notification).filter_by(type="automation_content_ready").all()
    assert len(n) == 1 and n[0].user_id == 1


def test_job_is_idempotent(db, mock_ai):
    service.run_daily_job(db)
    again = service.run_daily_job(db)
    assert again[1]["created"] == [] and again[1]["skipped"] == 4
    assert mock_ai["notes"] == 2 and mock_ai["guide"] == 2
    assert db.query(Notification).filter_by(type="automation_content_ready").count() == 1


def test_disabled_course_is_skipped(db, mock_ai):
    service.update_settings(db, 1, False, None, None)
    assert service.run_daily_job(db)[1]["disabled"] is True
    assert db.query(LectureNote).count() == 0 and mock_ai["notes"] == 0


def test_content_types_and_days_ahead(db, mock_ai):
    service.update_settings(db, 1, None, ["quiz"], 7)
    res = service.run_course(db, _course(db))
    # days_ahead=7 reaches week 2's topic as well: 3 topics, quiz only
    assert {c["type"] for c in res["created"]} == {"quiz"} and len(res["created"]) == 3
    assert db.query(LectureNote).count() == 0


def test_settings_validation(db):
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        service.update_settings(db, 1, None, ["bogus"], None)
    with pytest.raises(HTTPException):
        service.update_settings(db, 1, None, None, 99)


def test_quota_exhaustion_stops_generation(db, mock_ai, monkeypatch):
    monkeypatch.setattr("app.core.quota.settings.DAILY_GENERATION_LIMIT", 2)
    res = service.run_course(db, _course(db))
    assert res["quota_exhausted"] is True and len(res["created"]) == 2


def test_one_failed_item_does_not_stop_the_rest(db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("model down")
    monkeypatch.setattr(service, "generate_lecture_notes", boom)
    res = service.run_course(db, _course(db))
    assert len(res["errors"]) == 2 and len(res["created"]) == 2  # guides still made


def test_assignment_reminder_once_per_week_and_suppressed_by_assignment(db):
    course = _course(db)
    assert service.maybe_remind_assignment(db, course) is True
    assert service.maybe_remind_assignment(db, course) is False  # deduped
    assert db.query(Notification).filter_by(type="assignment_reminder").count() == 1
    db.query(Notification).delete()
    db.add(Assignment(course_id=course.id, teacher_id=course.teacher_id, title="HW1",
                      created_at=datetime.utcnow()))
    db.commit()
    assert service.maybe_remind_assignment(db, course) is False


def test_no_reminder_outside_schedule(db):
    course = _course(db)
    assert service.maybe_remind_assignment(db, course, date.today() + timedelta(days=60)) is False


# ── API ─────────────────────────────────────────────────────────────────────

def _client(db, user_id):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: db.query(User).get(user_id)
    from app.auth.routes import get_current_teacher
    app.dependency_overrides[get_current_teacher] = lambda: db.query(User).get(user_id)
    return TestClient(app)


def test_students_only_see_approved_notes_and_get_notified(db):
    service.run_course(db, _course(db))
    teacher, student = _client(db, 1), _client(db, 2)
    assert len(teacher.get("/api/automation/course/1/lecture-notes").json()) == 2
    assert student.get("/api/automation/course/1/lecture-notes").json() == []
    nid = teacher.get("/api/automation/course/1/lecture-notes").json()[0]["id"]
    assert student.get(f"/api/automation/course/1/lecture-notes/{nid}").status_code == 403
    assert student.get(f"/api/automation/course/1/lecture-notes/{nid}/docx").status_code == 403

    r = teacher.post(f"/api/automation/course/1/lecture-notes/{nid}/review", json={"approve": True})
    assert r.status_code == 200 and r.json()["status"] == "Approved"
    visible = student.get("/api/automation/course/1/lecture-notes").json()
    assert [n["id"] for n in visible] == [nid]
    assert student.get(f"/api/automation/course/1/lecture-notes/{nid}").status_code == 200
    n = db.query(Notification).filter_by(user_id=2, type="new_course_content").all()
    assert len(n) == 1


def test_teacher_edit_and_docx_download(db):
    service.run_course(db, _course(db))
    c = _client(db, 1)
    nid = c.get("/api/automation/course/1/lecture-notes").json()[0]["id"]
    edited = dict(NOTES, key_points=["edited point"])
    r = c.patch(f"/api/automation/course/1/lecture-notes/{nid}", json={"title": "My notes", "content": edited})
    assert r.status_code == 200 and r.json()["content"]["key_points"] == ["edited point"]
    assert r.json()["generated_by_ai"] is False
    d = c.get(f"/api/automation/course/1/lecture-notes/{nid}/docx")
    assert d.status_code == 200 and "wordprocessingml" in d.headers["content-type"]
    text = "\n".join(p.text for p in Document(io.BytesIO(d.content)).paragraphs)
    assert "edited point" in text and "Pair trace" in text and "CLO1" in text


def test_edit_rejects_bad_question_count_and_other_teacher_forbidden(db):
    service.run_course(db, _course(db))
    other = User(email="o@x.com", hashed_password="x", full_name="O", role="teacher")
    db.add(other)
    db.commit()
    nid = db.query(LectureNote).first().id
    assert _client(db, other.id).get("/api/automation/course/1/settings").status_code == 403
    assert _client(db, 1).patch(f"/api/automation/course/1/lecture-notes/{nid}",
                                json={"content": dict(NOTES, questions=[])}).status_code == 422


def test_automation_uses_the_shared_grounding_rule():
    """The daily job catches the shared GroundingError and skips ungrounded topics (see run_daily_job)."""
    from app.rag.retrieval import GroundingError
    assert service.GroundingError is GroundingError


def test_days_split_topics_in_schedule_order(db):
    from app.automation.merge import schedule_days
    days = schedule_days(db, db.query(Course).first().id, 2)
    assert [d["heading"] for d in days] == ["Week 1 · Day 1", "Week 1 · Day 2", "Week 2 · Day 1"]
    assert [d["topics"] for d in days] == [["For loops"], ["While loops"], ["Arrays"]]
    assert [d["heading"] for d in schedule_days(db, db.query(Course).first().id, 1)][0] == "Week 1 · Day 1"
    assert schedule_days(db, db.query(Course).first().id, 1)[0]["topics"] == ["For loops", "While loops"]


def test_merge_keeps_every_slide_in_order_and_fits_notes_in_an_hour(db):
    from app.automation.merge import merge_slides, merge_notes
    course = db.query(Course).first()
    for topic, n in (("While loops", 3), ("For loops", 4)):  # created in the "wrong" order on purpose
        db.add(GeneratedContent(course_id=course.id, catalog_id=course.catalog_id, concept_node_id=topic, concept_name=topic,
                                content_type="slides", title=f"Slides: {topic}",
                                payload_json=json.dumps({"slides": [{"title": f"{topic} {i}", "bullets": ["x"]} for i in range(n)]}),
                                created_by_teacher_id=course.teacher_id, status="PendingReview"))
        big = {**NOTES, "activity": {**NOTES["activity"], "duration_minutes": 50}}
        db.add(LectureNote(course_id=course.id, topic_name=topic, title=topic, content_json=json.dumps(big),
                           created_by_teacher_id=course.teacher_id, status="PendingReview"))
    db.commit()
    topics = ["For loops", "While loops"]
    ids = merge_slides(db, course, course.teacher_id, "Week 1", topics, decks=2)
    decks = [json.loads(db.get(GeneratedContent, i).payload_json)["slides"] for i in ids]
    flat = [s["title"] for d in decks for s in d]
    assert flat == [f"For loops {i}" for i in range(4)] + [f"While loops {i}" for i in range(3)]
    assert [len(d) for d in decks] == [4, 3]
    note = json.loads(db.get(LectureNote, merge_notes(db, course, course.teacher_id, "Week 1", "Week 1", topics)).content_json)
    assert len(note["key_points"]) == 8 and len(note["questions"]) == 12
    assert note["activity"]["duration_minutes"] <= 60


def test_merge_flashcards_and_study_guides_keep_everything_in_topic_order(db):
    from app.automation.merge import merge_flashcards, merge_study_guides
    course = db.query(Course).first()
    for topic in ("While loops", "For loops"):
        db.add(GeneratedContent(course_id=course.id, catalog_id=course.catalog_id, concept_node_id=topic, concept_name=topic,
                                content_type="flashcard", title=f"Flashcards: {topic}",
                                payload_json=json.dumps({"cards": [{"front": f"{topic} Q1", "back": "a"}, {"front": "Shared Q", "back": "a"}]}),
                                created_by_teacher_id=course.teacher_id, status="PendingReview"))
        db.add(GeneratedContent(course_id=course.id, catalog_id=course.catalog_id, concept_node_id=topic, concept_name=topic,
                                content_type="study_guide", title=f"Study Guide: {topic}",
                                payload_json=json.dumps({"summary": f"About {topic}", "key_points": [f"{topic} point", "Common point"],
                                                         "key_terms": [{"term": f"{topic} term", "definition": "d"}], "formulae": [],
                                                         "worked_example": None, "common_mistakes": ["m"], "connections": None}),
                                created_by_teacher_id=course.teacher_id, status="PendingReview"))
    db.commit()
    topics = ["For loops", "While loops"]
    cards = json.loads(db.get(GeneratedContent, merge_flashcards(db, course, course.teacher_id, "Week 1 · Day 1", topics)).payload_json)["cards"]
    assert [c["front"] for c in cards] == ["For loops Q1", "Shared Q", "While loops Q1"]
    guide = json.loads(db.get(GeneratedContent, merge_study_guides(db, course, course.teacher_id, "Week 1 · Day 1", topics)).payload_json)
    assert guide["summary"].index("For loops") < guide["summary"].index("While loops")
    assert guide["key_points"] == ["For loops point", "Common point", "While loops point"]
    assert len(guide["key_terms"]) == 2 and guide["common_mistakes"] == ["m"]
    # merged items are never merged again
    assert merge_flashcards(db, course, course.teacher_id, "Again", topics) is not None
    assert len(json.loads(db.get(GeneratedContent, merge_flashcards(db, course, course.teacher_id, "Again", topics)).payload_json)["cards"]) == 3


def test_merge_limits_are_per_day_and_spread_over_the_topics(db):
    from app.automation.merge import _spread, merge_flashcards, merge_slides
    assert [len(x) for x in _spread([list(range(10)), list(range(2)), list(range(10))], 9)] == [4, 2, 3] or \
        sum(len(x) for x in _spread([list(range(10)), list(range(2)), list(range(10))], 9)) == 9
    assert [len(x) for x in _spread([[1, 2], [3]], 0)] == [2, 1]
    course = db.query(Course).first()
    for topic in ("For loops", "While loops"):
        db.add(GeneratedContent(course_id=course.id, catalog_id=course.catalog_id, concept_node_id=topic, concept_name=topic,
                                content_type="flashcard", title=f"Flashcards: {topic}",
                                payload_json=json.dumps({"cards": [{"front": f"{topic} {i}", "back": "a"} for i in range(5)]}),
                                created_by_teacher_id=course.teacher_id, status="PendingReview"))
        db.add(GeneratedContent(course_id=course.id, catalog_id=course.catalog_id, concept_node_id=topic, concept_name=topic,
                                content_type="slides", title=f"Slides: {topic}",
                                payload_json=json.dumps({"slides": [{"title": f"{topic} {i}", "bullets": ["x"]} for i in range(6)]}),
                                created_by_teacher_id=course.teacher_id, status="PendingReview"))
    db.commit()
    topics = ["For loops", "While loops"]
    cards = json.loads(db.get(GeneratedContent, merge_flashcards(db, course, course.teacher_id, "D", topics, total=6)).payload_json)["cards"]
    assert [c["front"] for c in cards] == ["For loops 0", "For loops 1", "For loops 2", "While loops 0", "While loops 1", "While loops 2"]
    deck = json.loads(db.get(GeneratedContent, merge_slides(db, course, course.teacher_id, "D", topics, total=5)[0]).payload_json)["slides"]
    assert len(deck) == 5 and deck[0]["title"] == "For loops 0"


def test_lessons_show_only_approved_material_grouped_by_week_and_day(db):
    from app.automation.merge import lessons
    course = db.query(Course).first()
    topic = "For loops"
    db.add(GeneratedContent(course_id=course.id, catalog_id=course.catalog_id, concept_node_id=topic, concept_name=topic,
                            content_type="slides", title="Slides: For loops", payload_json=json.dumps({"slides": []}),
                            created_by_teacher_id=course.teacher_id, status="Approved"))
    db.add(GeneratedContent(course_id=course.id, catalog_id=course.catalog_id, concept_node_id=topic, concept_name=topic,
                            content_type="flashcard", title="Flashcards: For loops", payload_json=json.dumps({"cards": []}),
                            created_by_teacher_id=course.teacher_id, status="PendingReview"))
    db.add(LectureNote(course_id=course.id, topic_name=topic, title="Lecture Notes: For loops", content_json=json.dumps(NOTES),
                       created_by_teacher_id=course.teacher_id, status="Approved"))
    db.commit()
    weeks = lessons(db, course.id, 2)
    items = [i for w in weeks for d in w["days"] for i in d["items"]]
    assert sorted(i["kind"] for i in items) == ["note", "slides"]  # the pending flashcards are not shown
    day = next(d for w in weeks for d in w["days"] if d["items"])
    assert "slides" in day["summary"] and "lecture notes" in day["summary"]
