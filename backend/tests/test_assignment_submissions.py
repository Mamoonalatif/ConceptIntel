"""Assignments end to end: typed-text and file submissions, resubmission rules, the
teacher's status roster, reassign, and typed text flowing through grading, similarity
and mastery evidence. AI grading is stubbed; everything else runs for real."""
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database.connection import Base, get_db
from app.database.models import (
    User, Course, Enrollment, Assignment, AssignmentSubmission, CourseCatalog,
)
from app.auth.utils import hash_password, create_access_token
from app.assignments import grading_service, similarity_service, routes as assignment_routes

engine = create_engine("sqlite:///./test_assignments.db", connect_args={"check_same_thread": False})
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


LONG_ANSWER = (
    "Recursion solves a problem by reducing it to a smaller instance of the same problem until "
    "a base case is reached. Each call adds a frame to the call stack, so a missing base case "
    "causes a stack overflow. Factorial of n is n times factorial of n minus one, stopping at one."
)


def _headers(email, role, user_id):
    return {"Authorization": f"Bearer {create_access_token({'sub': email, 'role': role, 'user_id': user_id})}"}


@pytest.fixture(autouse=True)
def world(monkeypatch):
    # Background threads open their own real DB session - keep tests hermetic.
    monkeypatch.setattr(similarity_service, "refresh_similarity_background", lambda *_a, **_k: None)
    monkeypatch.setattr(assignment_routes, "_notify_assignment_posted_background", lambda *_a, **_k: None)

    # Other test modules install their own get_db override at import time; take it over
    # for these tests and give it back afterwards.
    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    teacher = User(email="t@test.com", hashed_password=hash_password("x"), full_name="Dr T", role="teacher", is_verified=True)
    s1 = User(email="s1@test.com", hashed_password=hash_password("x"), full_name="Alice", role="student", is_verified=True)
    s2 = User(email="s2@test.com", hashed_password=hash_password("x"), full_name="Bob", role="student", is_verified=True)
    db.add_all([teacher, s1, s2])
    db.commit()
    catalog = CourseCatalog(name="Programming Fundamentals", code="PF101")
    db.add(catalog)
    db.commit()
    course = Course(name="PF", code="PF-1", semester="S", enrollment_code="ENR1", max_students=30,
                    status="Open", teacher_id=teacher.id, catalog_id=catalog.id)
    db.add(course)
    db.commit()
    db.add_all([Enrollment(student_id=s1.id, course_id=course.id), Enrollment(student_id=s2.id, course_id=course.id)])
    db.commit()
    ids = dict(teacher=teacher.id, s1=s1.id, s2=s2.id, course=course.id)
    db.close()
    yield ids
    Base.metadata.drop_all(bind=engine)
    if previous_override is not None:
        app.dependency_overrides[get_db] = previous_override


@pytest.fixture
def client():
    return TestClient(app)


def _teacher(w):
    return _headers("t@test.com", "teacher", w["teacher"])


def _student(w, n=1):
    return _headers(f"s{n}@test.com", "student", w[f"s{n}"])


def _make_assignment(client, w, due=None, **extra):
    data = {"title": "Recursion essay", "description": "Explain recursion.", "points": "100", **extra}
    if due is not None:
        data["due_date"] = due.isoformat()
    r = client.post(f"/api/courses/{w['course']}/assignments", data=data, headers=_teacher(w))
    assert r.status_code == 201, r.text
    return r.json()


def _submit_text(client, w, aid, text, n=1):
    return client.post(f"/api/courses/{w['course']}/assignments/{aid}/submit", data={"text": text}, headers=_student(w, n))


def _stub_ai(monkeypatch, seen=None):
    def fake(title, desc, submission_text, concepts, course_material="", rubric_criteria=None):
        if seen is not None:
            seen.append(submission_text)
        return {
            "overall_grade": 80.0, "overall_feedback": "Good.", "criterion_scores": [],
            "concept_scores": [{"concept_name": "Recursion", "score": 70, "feedback": "ok"}],
            "misconceptions": [],
        }
    monkeypatch.setattr(grading_service, "grade_submission_text", fake)


# ---- submitting ---------------------------------------------------------------

def test_student_submits_typed_text(client, world):
    a = _make_assignment(client, world)
    r = _submit_text(client, world, a["id"], "  My answer about recursion.  ")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["text_body"] == "My answer about recursion."
    assert body["file_filename"] is None and body["is_late"] is False

    # Appears on the student's assignment list as their own submission.
    mine = client.get(f"/api/courses/{world['course']}/assignments", headers=_student(world)).json()[0]["my_submission"]
    assert mine["text_body"] == "My answer about recursion."


def test_student_submits_file(client, world):
    a = _make_assignment(client, world)
    r = client.post(f"/api/courses/{world['course']}/assignments/{a['id']}/submit",
                    files={"file": ("answer.txt", LONG_ANSWER.encode(), "text/plain")}, headers=_student(world))
    assert r.status_code == 201, r.text
    assert r.json()["file_filename"] == "answer.txt" and r.json()["text_body"] is None


def test_submit_requires_exactly_one_mode(client, world):
    a = _make_assignment(client, world)
    url = f"/api/courses/{world['course']}/assignments/{a['id']}/submit"
    assert client.post(url, data={"text": "   "}, headers=_student(world)).status_code == 400
    both = client.post(url, data={"text": "x"}, files={"file": ("a.txt", b"hi", "text/plain")}, headers=_student(world))
    assert both.status_code == 400


def test_resubmit_switches_mode_before_deadline(client, world):
    a = _make_assignment(client, world, due=datetime.utcnow() + timedelta(days=2))
    assert _submit_text(client, world, a["id"], "first draft").status_code == 201
    r = client.post(f"/api/courses/{world['course']}/assignments/{a['id']}/submit",
                    files={"file": ("v2.txt", b"second version", "text/plain")}, headers=_student(world))
    assert r.status_code == 201 and r.json()["file_filename"] == "v2.txt" and r.json()["text_body"] is None
    r = _submit_text(client, world, a["id"], "third, typed again")
    assert r.json()["text_body"] == "third, typed again" and r.json()["file_filename"] is None


def test_resubmit_blocked_after_deadline_but_first_late_submit_allowed(client, world):
    past = datetime.utcnow() - timedelta(days=1)
    a = _make_assignment(client, world, due=past)
    late = _submit_text(client, world, a["id"], "better late than never")
    assert late.status_code == 201 and late.json()["is_late"] is True
    assert _submit_text(client, world, a["id"], "changed my mind").status_code == 409


def test_cannot_resubmit_once_graded(client, world, monkeypatch):
    _stub_ai(monkeypatch)
    a = _make_assignment(client, world)
    sid = _submit_text(client, world, a["id"], LONG_ANSWER).json()["id"]
    base = f"/api/courses/{world['course']}/assignments/{a['id']}/submissions/{sid}/grade"
    client.post(base, headers=_teacher(world))
    assert client.post(base + "/approve", headers=_teacher(world)).status_code == 200
    assert _submit_text(client, world, a["id"], "redo").status_code == 409


def test_resubmit_discards_pending_ai_draft(client, world, monkeypatch):
    _stub_ai(monkeypatch)
    a = _make_assignment(client, world, due=datetime.utcnow() + timedelta(days=2))
    sid = _submit_text(client, world, a["id"], LONG_ANSWER).json()["id"]
    g = client.post(f"/api/courses/{world['course']}/assignments/{a['id']}/submissions/{sid}/grade", headers=_teacher(world))
    assert g.json()["grade_status"] == "PendingReview"
    _submit_text(client, world, a["id"], LONG_ANSWER + " More.")
    subs = client.get(f"/api/courses/{world['course']}/assignments/{a['id']}/submissions", headers=_teacher(world)).json()
    assert subs[0]["grade_status"] == "Ungraded" and subs[0]["grade"] is None


# ---- grading pipeline ---------------------------------------------------------

def test_typed_text_is_graded_and_approved_with_mastery_evidence(client, world, monkeypatch):
    seen: list = []
    _stub_ai(monkeypatch, seen)
    a = _make_assignment(client, world)
    sid = _submit_text(client, world, a["id"], LONG_ANSWER).json()["id"]
    base = f"/api/courses/{world['course']}/assignments/{a['id']}/submissions/{sid}/grade"

    g = client.post(base, headers=_teacher(world))
    assert g.status_code == 200, g.text
    assert seen == [LONG_ANSWER], "the typed body must be what the grader receives"
    assert g.json()["grade_status"] == "PendingReview"

    # Hidden from the student until approved.
    mine = client.get(f"/api/courses/{world['course']}/assignments", headers=_student(world)).json()[0]["my_submission"]
    assert mine["grade"] is None and mine["grade_status"] == "PendingReview"

    assert client.post(base + "/approve", headers=_teacher(world)).status_code == 200
    mine = client.get(f"/api/courses/{world['course']}/assignments", headers=_student(world)).json()[0]["my_submission"]
    assert mine["grade_status"] == "Approved" and mine["grade"] == 80.0
    assert mine["concept_feedback"] and mine["concept_feedback"][0]["concept_name"] == "Recursion"

    from app.database.models import MasteryEvidence
    db = TestingSessionLocal()
    rows = db.query(MasteryEvidence).filter(MasteryEvidence.source_type == "assignment", MasteryEvidence.source_id == sid).all()
    db.close()
    assert len(rows) == 1 and rows[0].student_id == world["s1"]


def test_get_submission_text_prefers_typed_body():
    sub = AssignmentSubmission(text_body="typed", file_url=None, file_filename=None)
    assert grading_service.get_submission_text(sub) == "typed"
    assert grading_service.get_submission_text(AssignmentSubmission(text_body=None, file_url=None)) == ""


def test_similarity_flags_copied_typed_answers(client, world):
    a = _make_assignment(client, world)
    _submit_text(client, world, a["id"], LONG_ANSWER, n=1)
    _submit_text(client, world, a["id"], LONG_ANSWER, n=2)
    r = client.post(f"/api/courses/{world['course']}/assignments/{a['id']}/similarity/check", headers=_teacher(world))
    assert r.status_code == 200
    by_name = {s["student_name"]: s for s in r.json()}
    assert by_name["Alice"]["similarity"]["level"] == "high"
    assert by_name["Alice"]["similarity"]["matches"][0]["student_name"] == "Bob"


def test_teacher_can_download_typed_answer(client, world):
    a = _make_assignment(client, world)
    sid = _submit_text(client, world, a["id"], "hello text").json()["id"]
    r = client.get(f"/api/courses/{world['course']}/assignments/{a['id']}/submissions/{sid}/download", headers=_teacher(world))
    assert r.status_code == 200 and r.content == b"hello text"


# ---- teacher dashboard --------------------------------------------------------

def test_roster_statuses_and_counts(client, world, monkeypatch):
    _stub_ai(monkeypatch)
    a = _make_assignment(client, world, due=datetime.utcnow() + timedelta(days=1))
    base = f"/api/courses/{world['course']}/assignments/{a['id']}"

    roster = {e["student_name"]: e["status"] for e in client.get(base + "/roster", headers=_teacher(world)).json()}
    assert roster == {"Alice": "Assigned", "Bob": "Assigned"}

    sid = _submit_text(client, world, a["id"], "work").json()["id"]
    roster = {e["student_name"]: e["status"] for e in client.get(base + "/roster", headers=_teacher(world)).json()}
    assert roster == {"Alice": "Submitted", "Bob": "Assigned"}

    client.post(f"{base}/submissions/{sid}/grade", headers=_teacher(world))
    client.post(f"{base}/submissions/{sid}/grade/approve", headers=_teacher(world))
    roster = {e["student_name"]: e["status"] for e in client.get(base + "/roster", headers=_teacher(world)).json()}
    assert roster["Alice"] == "Graded"

    listed = client.get(f"/api/courses/{world['course']}/assignments", headers=_teacher(world)).json()[0]
    assert (listed["enrolled_count"], listed["submission_count"], listed["graded_count"]) == (2, 1, 1)
    assert listed["to_review_count"] == 0 and listed["missing_count"] == 0


def test_roster_marks_missing_and_late_after_deadline(client, world):
    past = datetime.utcnow() - timedelta(hours=3)
    a = _make_assignment(client, world, due=past)
    _submit_text(client, world, a["id"], "very late", n=1)
    base = f"/api/courses/{world['course']}/assignments/{a['id']}"
    roster = {e["student_name"]: e["status"] for e in client.get(base + "/roster", headers=_teacher(world)).json()}
    assert roster == {"Alice": "Late", "Bob": "Missing"}
    listed = client.get(f"/api/courses/{world['course']}/assignments", headers=_teacher(world)).json()[0]
    assert (listed["missing_count"], listed["late_count"]) == (1, 1)


def test_roster_is_teacher_only(client, world):
    a = _make_assignment(client, world)
    r = client.get(f"/api/courses/{world['course']}/assignments/{a['id']}/roster", headers=_student(world))
    assert r.status_code == 403


# ---- create / edit / reassign -------------------------------------------------

def test_create_with_concept_link_and_edit(client, world):
    a = _make_assignment(client, world, concept_node_id="cat1:recursion", concept_name="Recursion")
    assert a["concept_name"] == "Recursion"
    base = f"/api/courses/{world['course']}/assignments/{a['id']}"
    r = client.patch(base, json={"title": "Recursion essay v2", "points": 50, "concept_node_id": ""}, headers=_teacher(world))
    assert r.status_code == 200
    assert r.json()["title"] == "Recursion essay v2" and r.json()["points"] == 50 and r.json()["concept_name"] is None


def test_edit_can_clear_due_date(client, world):
    a = _make_assignment(client, world, due=datetime.utcnow() + timedelta(days=1))
    r = client.patch(f"/api/courses/{world['course']}/assignments/{a['id']}", json={"clear_due_date": True}, headers=_teacher(world))
    assert r.json()["due_date"] is None


def test_replace_attachment(client, world):
    a = _make_assignment(client, world)
    r = client.post(f"/api/courses/{world['course']}/assignments/{a['id']}/attachment",
                    files={"file": ("brief.txt", b"the brief", "text/plain")}, headers=_teacher(world))
    assert r.status_code == 200 and r.json()["attachment_filename"] == "brief.txt"


def test_reassign_reopens_returned_work(client, world, monkeypatch):
    _stub_ai(monkeypatch)
    a = _make_assignment(client, world, due=datetime.utcnow() - timedelta(days=1))
    base = f"/api/courses/{world['course']}/assignments/{a['id']}"
    sid = _submit_text(client, world, a["id"], LONG_ANSWER).json()["id"]
    client.post(f"{base}/submissions/{sid}/grade", headers=_teacher(world))
    client.post(f"{base}/submissions/{sid}/grade/approve", headers=_teacher(world))
    assert _submit_text(client, world, a["id"], "again").status_code == 409

    new_due = (datetime.utcnow() + timedelta(days=3)).isoformat()
    r = client.post(base + "/reassign", json={"due_date": new_due, "reopen_student_ids": [world["s1"]]}, headers=_teacher(world))
    assert r.status_code == 200, r.text
    again = _submit_text(client, world, a["id"], "revised answer")
    assert again.status_code == 201 and again.json()["is_late"] is False and again.json()["grade_status"] == "Ungraded"


def test_student_cannot_manage_assignments(client, world):
    a = _make_assignment(client, world)
    base = f"/api/courses/{world['course']}/assignments/{a['id']}"
    assert client.post(base + "/reassign", json={"due_date": datetime.utcnow().isoformat()}, headers=_student(world)).status_code == 403
    assert client.patch(base, json={"title": "x"}, headers=_student(world)).status_code == 403


def test_ai_style_and_material_reports_are_local_and_cautious():
    plain = "I wrote this myself and it's a bit messy. " * 5
    assert similarity_service.ai_style_report(plain)["level"] == "none"  # too short to judge
    stock = ("It is important to note that this plays a crucial role. Furthermore, we delve into a robust, multifaceted idea. "
             "In conclusion, the approach is pivotal and seamless. ") * 6
    r = similarity_service.ai_style_report(stock)
    assert r["level"] in ("low", "medium") and r["signals"]
    sh = similarity_service._shingles(similarity_service._tokens("the quick brown fox jumps over the lazy dog again and again today"))
    rep = similarity_service.material_report(sh, {"notes.pdf": set(sh), "other.pdf": {"no match here at all"}})
    assert rep["level"] == "high" and rep["matches"][0]["file_name"] == "notes.pdf" and len(rep["matches"]) == 1


def test_viva_questions_marks_and_web_check_setup(client, world, monkeypatch):
    a = _make_assignment(client, world)
    sid = _submit_text(client, world, a["id"], LONG_ANSWER, n=1).json()["id"]
    base = f"/api/courses/{world['course']}/assignments/{a['id']}/submissions/{sid}"
    from app.assignments import viva_service
    monkeypatch.setattr(viva_service, "generate_questions", lambda *a, **k: [{"question": "Why did you loop here?", "listen_for": "Explains the loop"}])
    r = client.post(f"{base}/viva/questions", headers=_teacher(world))
    assert r.status_code == 200 and r.json()["viva"]["questions"][0]["question"].startswith("Why")
    r = client.put(f"{base}/viva", json={"marks": 7, "max_marks": 10, "notes": "Solid", "held": True}, headers=_teacher(world))
    viva = r.json()["viva"]
    assert viva["marks"] == 7 and viva["held"] is True and viva["questions"]  # questions kept
    assert client.put(f"{base}/viva", json={"marks": 11, "max_marks": 10}, headers=_teacher(world)).status_code == 400
    from app.config import settings
    for name in ("SERPER_API_KEY", "GOOGLE_SEARCH_API_KEY", "GOOGLE_SEARCH_CX"):
        monkeypatch.setattr(settings, name, "")  # whatever the developer's .env holds
    assert client.post(f"{base}/web-check", headers=_teacher(world)).status_code == 400  # no search key configured


def test_web_check_uses_serper_when_keyed(monkeypatch):
    from app.assignments import web_check_service as w
    from app.config import settings
    monkeypatch.setattr(settings, "SERPER_API_KEY", "k")
    sentence = "a variable is a named location in memory that stores a value which can change while the program runs"

    class R:
        status_code = 200
        text = ""
        def json(self): return {"organic": [{"link": "https://x.test/a", "title": "Variables", "snippet": sentence}]}
    monkeypatch.setattr(w.requests, "post", lambda *a, **k: R())
    assert w.configured()
    out = w.check_text(sentence + ". " + "Another filler sentence about something else entirely that is long enough to count here.")
    assert out["matches"] and out["matches"][0]["url"] == "https://x.test/a"


def test_approve_all_returns_every_pending_ai_grade(client, world, monkeypatch):
    _stub_ai(monkeypatch)
    a = _make_assignment(client, world)
    base = f"/api/courses/{world['course']}/assignments/{a['id']}"
    sid = _submit_text(client, world, a["id"], LONG_ANSWER, n=1).json()["id"]
    client.post(f"{base}/submissions/{sid}/grade", headers=_teacher(world))
    r = client.post(f"{base}/grades/approve-all", headers=_teacher(world))
    assert r.status_code == 200
    assert [s["grade_status"] for s in r.json()] == ["Approved"]


def test_task_scores_are_cleaned_and_shown_task_by_task():
    tasks = [{"title": "Predict output", "marks": 10, "description": "x"}, {"title": "Write a program", "marks": 20, "description": "y"}]
    raw = [{"task": 1, "marks_earned": 15, "why": "Correct output."}, {"task": 2, "marks_earned": 12.5, "why": "Missing the file check."}]
    clean = grading_service._clean_task_scores(raw, tasks)
    assert clean[0]["marks_earned"] == 10.0 and clean[1]["max_marks"] == 20.0  # clamped to the task's max
    text = grading_service.format_feedback_text({"overall_feedback": "Solid work.", "task_scores": clean, "criterion_scores": [{"title": "C", "points_earned": 1, "max_points": 2}]})
    assert "- Task 1: Predict output (10/10): Correct output." in text and "- Task 2: Write a program (12.5/20)" in text
    assert "C (1/2)" not in text  # tasks only
    assert grading_service._clean_task_scores(raw, None) == []
