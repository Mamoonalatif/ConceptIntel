"""Coverage report, rating sheet and failed-run cleanup (no AI calls)."""
import csv
import io

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.curriculum import routes, teacher_tools
from app.database.connection import Base
from app.database.models import Course, CourseCatalog, GraphBuildJob, GraphBuildJobChapter, GraphRevision, OutlineChapter, User

HIER = [
    {"number": 1, "title": "Basics", "topics": [
        {"name": "Variables", "extra": False, "concepts": [
            {"id": "a", "name": "Variable", "chapter_summary": "Named storage.", "adds_nothing": False,
             "evidence": "A variable is a named storage location."}]},
        {"name": "Operators", "extra": False, "concepts": []},
        {"name": "Bonus", "extra": True, "concepts": []},
    ]},
    {"number": 2, "title": "Loops", "topics": [{"name": "while", "extra": False, "concepts": []}]},
    {"number": 3, "title": "Arrays", "topics": []},
]


def test_coverage_reports_gaps_and_next_step():
    r = teacher_tools.concept_coverage(HIER, [{"number": 1, "ready": True}, {"number": 2, "ready": True},
                                              {"number": 3, "ready": False}])
    by = {c["number"]: c for c in r["chapters"]}
    assert by[1]["state"] == "gaps" and by[1]["empty_topics"] == ["Operators"]  # an "extra" topic is not a gap
    assert by[1]["without_evidence"] == 0
    assert by[2]["state"] == "not_generated"
    assert by[3]["state"] == "no_text"
    assert r["totals"]["concepts"] == 1 and r["totals"]["empty_topics"] == 2


def test_rating_sheet_has_a_row_per_concept_and_blank_rating_columns():
    rows = list(csv.reader(io.StringIO(teacher_tools.rating_sheet_csv(HIER).lstrip("﻿"))))
    assert rows[0] == teacher_tools.RATING_COLUMNS
    assert len(rows) == 2
    assert rows[1][2] == "Variable" and "named storage" in rows[1][4] and rows[1][5] == rows[1][6] == ""


def test_rating_sheet_neutralises_spreadsheet_formulas():
    hier = [{"number": 1, "title": "T", "topics": [{"name": "x", "extra": False, "concepts": [
        {"id": "1", "name": "=HYPERLINK(\"http://evil\")", "chapter_summary": "+cmd", "evidence": ""}]}]}]
    row = list(csv.reader(io.StringIO(teacher_tools.rating_sheet_csv(hier).lstrip("﻿"))))[1]
    assert row[2].startswith("'=") and row[3].startswith("'+")


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    tables = [m.__table__ for m in (User, CourseCatalog, Course, OutlineChapter, GraphBuildJob, GraphBuildJobChapter, GraphRevision)]
    Base.metadata.create_all(bind=engine, tables=tables)
    s = sessionmaker(bind=engine)()
    t = User(email="t@x.com", hashed_password="x", full_name="T", role="teacher")
    cat = CourseCatalog(name="PF", code="PF")
    s.add_all([t, cat]); s.commit()
    s.add(Course(name="PF", code="PF1", semester="F26", enrollment_code="E", max_students=5, status="Open",
                 teacher_id=t.id, catalog_id=cat.id)); s.commit()
    yield s


def _job(db, status):
    c = db.query(Course).first()
    j = GraphBuildJob(catalog_id=c.catalog_id, course_id=c.id, triggered_by_teacher_id=c.teacher_id, status=status)
    db.add(j); db.commit()
    return j


def test_clear_failed_runs_removes_only_failed_runs_without_a_revision(db):
    course, teacher = db.query(Course).first(), db.query(User).first()
    failed, keep_running, keep_review = _job(db, "Failed"), _job(db, "Queued"), _job(db, "AwaitingTeacherReview")
    failed_with_rev = _job(db, "Failed")
    db.add(GraphRevision(job_id=failed_with_rev.id, catalog_id=course.catalog_id, diff_json="{}",
                         submitted_by_teacher_id=teacher.id)); db.commit()
    ids = {keep_running.id, keep_review.id, failed_with_rev.id}
    assert routes.clear_failed_runs(course.id, db, teacher) == {"removed": 1}
    assert {j.id for j in db.query(GraphBuildJob).all()} == ids


def test_coverage_works_from_the_outline_before_anything_is_generated():
    outline = [{"number": 1, "title": "Basics", "topics": ["Variables", "Operators"]},
               {"number": 2, "title": "Loops", "topics": ["while"]}]
    r = teacher_tools.concept_coverage([], [{"number": 1, "ready": True}, {"number": 2, "ready": False}], outline)
    assert [c["state"] for c in r["chapters"]] == ["not_generated", "no_text"]
    assert r["chapters"][0]["empty_topics"] == ["Variables", "Operators"]
    assert r["totals"]["chapters"] == 2 and r["totals"]["concepts"] == 0
