"""A student's own practice sets: private to them, never in a teacher's list or another student's, deletable by the owner.
In-memory SQLite, no AI call (the background job is stubbed)."""
import json
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.routes import get_current_user
from app.content_generation.routes import generate as gen_routes
from app.content_generation.routes import router as content_router
from app.database.connection import Base, get_db
from app.database.models import (
    Course, CourseCatalog, ContentGenerationJob, DailyGenerationUsage, Enrollment, GeneratedContent, StudyCardState, User,
)
from app.study.routes import router as study_router

TABLES = [m.__table__ for m in (User, CourseCatalog, Course, Enrollment, GeneratedContent, ContentGenerationJob, DailyGenerationUsage, StudyCardState)]


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=TABLES)
    db = sessionmaker(bind=engine)()
    teacher = User(email="t@x.com", hashed_password="x", full_name="T", role="teacher")
    a = User(email="a@x.com", hashed_password="x", full_name="A", role="student")
    b = User(email="b@x.com", hashed_password="x", full_name="B", role="student")
    cat = CourseCatalog(name="PF", code="PF101")
    db.add_all([teacher, a, b, cat]); db.commit()
    course = Course(name="PF", code="PF101", semester="F26", enrollment_code="E", status="Open", teacher_id=teacher.id,
                    catalog_id=cat.id, start_date=date.today() - timedelta(days=1))
    db.add(course); db.commit()
    db.add_all([Enrollment(student_id=a.id, course_id=course.id, status="Active"), Enrollment(student_id=b.id, course_id=course.id, status="Active")])
    items = {}
    for key, status, owner in (("mine", "Private", a), ("shared", "Approved", teacher)):
        g = GeneratedContent(course_id=course.id, catalog_id=cat.id, concept_node_id="c1", concept_name="Loops", content_type="flashcard",
                             title=key, payload_json=json.dumps({"cards": [{"front": "f", "back": "b"}, {"front": "f2", "back": "b2"}]}),
                             status=status, created_by_teacher_id=owner.id)
        db.add(g); db.flush(); items[key] = g.id
    db.commit()

    app = FastAPI()
    app.include_router(content_router)
    app.include_router(study_router)
    who = {"u": a}
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: who["u"]
    from app.auth.routes import get_current_student
    app.dependency_overrides[get_current_student] = lambda: who["u"]
    monkeypatch.setattr(gen_routes, "run_generation_job", lambda *a, **k: None)
    monkeypatch.setattr(gen_routes, "_resolve_target_concept", lambda cat_id, p: {"node_id": p.concept_node_id, "name": p.concept_name})
    monkeypatch.setattr(gen_routes, "ensure_groundable", lambda *a, **k: None)
    yield {"client": TestClient(app), "who": who, "a": a, "b": b, "teacher": teacher, "course": course, "items": items, "db": db}
    db.close()


def _titles(client, cid):
    return sorted(i["title"] for i in client.get(f"/courses/{cid}/content").json())


def test_private_set_is_visible_only_to_its_owner(env):
    c, cid = env["client"], env["course"].id
    assert _titles(c, cid) == ["mine", "shared"]                      # owner sees both
    env["who"]["u"] = env["b"]
    assert _titles(c, cid) == ["shared"]                              # another student does not
    assert c.get(f"/courses/{cid}/content/{env['items']['mine']}").status_code == 404
    env["who"]["u"] = env["teacher"]
    assert _titles(c, cid) == ["shared"]                              # the teacher does not either
    assert c.get(f"/courses/{cid}/content/{env['items']['mine']}").status_code == 404


def test_study_overview_and_drills_respect_ownership(env):
    c, cid = env["client"], env["course"].id
    mine = c.get(f"/courses/{cid}/study/overview").json()
    assert {s["title"]: s["is_mine"] for s in mine} == {"mine": True, "shared": False}
    env["who"]["u"] = env["b"]
    assert [s["title"] for s in c.get(f"/courses/{cid}/study/overview").json()] == ["shared"]
    assert c.get(f"/courses/{cid}/study/{env['items']['mine']}/learn").status_code == 404


def test_make_my_own_queues_a_private_job_and_delete_is_owner_only(env):
    c, cid = env["client"], env["course"].id
    body = {"concept_node_id": "c1", "concept_name": "Loops", "content_type": "flashcard", "source_text": "pasted", "extra_concept_ids": ["c2"]}
    r = c.post(f"/courses/{cid}/content/my-practice", json=body)
    assert r.status_code == 202
    job = env["db"].query(ContentGenerationJob).first()
    assert job.teacher_id == env["a"].id
    req = json.loads(job.request_json)
    assert req["source_text"] == "" and req["extra_concept_ids"] == []   # students get a plain, course-grounded set
    assert c.post(f"/courses/{cid}/content/my-practice", json={**body, "content_type": "assignment"}).status_code == 400
    env["who"]["u"] = env["b"]
    assert c.delete(f"/courses/{cid}/content/my-practice/{env['items']['mine']}").status_code == 404
    env["who"]["u"] = env["a"]
    assert c.delete(f"/courses/{cid}/content/my-practice/{env['items']['mine']}").status_code == 204
    assert _titles(c, cid) == ["shared"]
