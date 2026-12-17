"""Search / semester / status filters and paging on the course lists (defaults still return everything)."""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.courses import routes
from app.database.connection import Base
from app.database.models import Course, CourseCatalog, User


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[m.__table__ for m in (User, CourseCatalog, Course)])
    s = sessionmaker(bind=engine)()
    t = User(email="t@x.com", hashed_password="x", full_name="T", role="teacher")
    s.add(t); s.commit()
    s.add_all([CourseCatalog(name="Programming Fundamentals", code="CS101"),
               CourseCatalog(name="Calculus 50% Edition", code="MT101"),
               CourseCatalog(name="Data Structures", code="CS201")])
    rows = [("Programming Fundamentals", "PF1", "Fall 2026", "Open"), ("Programming Fundamentals", "PF2", "Spring 2027", "Open"),
            ("Data Structures", "DS1", "Fall 2026", "Closed"), ("Calculus", "MT1", "Fall 2026", "Open")]
    for i, (n, c, sem, st) in enumerate(rows):
        s.add(Course(name=n, code=c, semester=sem, enrollment_code=f"E{i}", max_students=5, status=st, teacher_id=t.id))
    s.commit()
    yield s


def _teacher(db):
    return db.query(User).first()


def test_defaults_return_everything(db):
    assert len(routes.get_teacher_courses(None, None, None, None, 0, db, _teacher(db))) == 4
    assert len(routes.list_catalog(None, None, 0, db, None)) == 3


def test_search_semester_status_filters_combine(db):
    t = _teacher(db)
    assert {c.code for c in routes.get_teacher_courses("programming", None, None, None, 0, db, t)} == {"PF1", "PF2"}
    assert {c.code for c in routes.get_teacher_courses(None, "Fall 2026", None, None, 0, db, t)} == {"PF1", "DS1", "MT1"}
    assert {c.code for c in routes.get_teacher_courses(None, "Fall 2026", "Open", None, 0, db, t)} == {"PF1", "MT1"}
    assert {c.code for c in routes.get_teacher_courses("ds1", None, None, None, 0, db, t)} == {"DS1"}  # code, any case


def test_paging(db):
    t = _teacher(db)
    first = routes.get_teacher_courses(None, None, None, 3, 0, db, t)
    rest = routes.get_teacher_courses(None, None, None, 3, 3, db, t)
    assert len(first) == 3 and len(rest) == 1
    assert {c.id for c in first}.isdisjoint({c.id for c in rest})


def test_percent_in_search_is_literal_not_a_wildcard(db):
    assert [c.code for c in routes.list_catalog("50%", None, 0, db, None)] == ["MT101"]
    assert routes.list_catalog("%", None, 0, db, None)[0].code == "MT101"  # only the one name containing a real %


def test_all_courses_filters_for_a_plain_user(db):
    user = SimpleNamespace(id=999, role="student", is_course_coordinator=False, is_program_coordinator=False)
    assert {c.code for c in routes.get_all_courses("fund", "Spring 2027", None, None, 0, db, user)} == {"PF2"}
