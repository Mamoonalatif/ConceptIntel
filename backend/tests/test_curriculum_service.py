"""DB-level tests of the outline-first flow (in-memory SQLite, only the tables involved)."""
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.curriculum import service
from app.database.connection import Base
from app.database.models import (
    Course, CourseCatalog, FileChapterSegment, GraphBuildJob, GraphBuildJobChapter, OutlineChapter,
    OutlineTopic, UploadedFile, User,
)

TABLES = [m.__table__ for m in (
    User, CourseCatalog, Course, UploadedFile, OutlineChapter, OutlineTopic, FileChapterSegment,
    GraphBuildJob, GraphBuildJobChapter,
)]
BODY = ("The subject matter is explained here in some detail across a few sentences. " * 10) + "\n"

STRUCTURE = [
    {"number": 1, "title": "Number Systems", "topics": ["Binary", "Conversions"]},
    {"number": 2, "title": "Boolean Algebra", "topics": ["Laws"]},
    {"number": 3, "title": "Logic Gates", "topics": []},
]


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=TABLES)
    session = sessionmaker(bind=engine)()
    teacher = User(email="t@x.com", hashed_password="x", full_name="T", role="teacher")
    catalog = CourseCatalog(name="Digital Logic", code="DLD")
    session.add_all([teacher, catalog])
    session.commit()
    session.add(Course(name="DLD", code="DLD1", semester="F26", enrollment_code="E1", max_students=5,
                       status="Open", teacher_id=teacher.id, catalog_id=catalog.id))
    session.commit()
    yield session
    session.close()


def _file(db, text, kind="material", status="Completed"):
    f = UploadedFile(course_id=1, teacher_id=1, filename="book.pdf", file_url="x", file_type="pdf",
                     file_size=1, material_kind=kind, status=status, extracted_text=text)
    db.add(f)
    db.commit()
    return f


def _code(exc_info):
    return exc_info.value.status_code


def test_outline_must_be_approved_before_content_is_assigned(db):
    service.save_outline(db, 1, STRUCTURE)
    assert service.outline_status(service.get_outline(db, 1)) == "Draft"
    f = _file(db, BODY)
    with pytest.raises(HTTPException) as e:
        service.declare_file_chapters(db, f, 1, [1])
    assert _code(e) == 409
    with pytest.raises(HTTPException) as e:
        service.check_chapter_ids(db, 1, [1])
    assert _code(e) == 409


def test_single_chapter_upload_only_covers_that_chapter(db):
    service.save_outline(db, 1, STRUCTURE)
    service.approve_outline(db, 1)
    ch = {c.number: c.id for c in service.get_outline(db, 1)}
    f = _file(db, BODY)                                   # text already extracted
    rows = service.declare_file_chapters(db, f, 1, [ch[2]])
    assert [(r.chapter_id, r.method) for r in rows] == [(ch[2], "whole_file")]

    cov = {c["number"]: c for c in service.chapter_coverage(db, 1, 1)}
    assert cov[2]["ready"] and not cov[1]["ready"] and not cov[3]["ready"]

    assert service.validate_generation_request(db, 1, 1, [ch[2]])[0].number == 2
    with pytest.raises(HTTPException) as e:           # chapter 1 has no PDF -> no concepts for it
        service.validate_generation_request(db, 1, 1, [ch[1], ch[2]])
    assert _code(e) == 400 and "Chapter 1" in e.value.detail and "no content uploaded" in e.value.detail


def test_two_chapters_in_one_pdf_are_split_by_headings(db):
    service.save_outline(db, 1, STRUCTURE)
    service.approve_outline(db, 1)
    ch = {c.number: c.id for c in service.get_outline(db, 1)}
    text = "Chapter 2: Boolean Algebra\n" + BODY * 2 + "Chapter 3: Logic Gates\n" + BODY * 2
    f = _file(db, text)
    service.declare_file_chapters(db, f, 1, [ch[2], ch[3]])

    texts = service.chapter_texts(db, 1, [ch[2], ch[3]])
    assert texts[ch[2]].startswith("Chapter 2") and "Logic Gates" not in texts[ch[2]]
    assert texts[ch[3]].startswith("Chapter 3")
    assert len(service.validate_generation_request(db, 1, 1, [ch[2], ch[3]])) == 2


def test_segmentation_runs_when_text_arrives_after_declaration(db):
    service.save_outline(db, 1, STRUCTURE)
    service.approve_outline(db, 1)
    ch = {c.number: c.id for c in service.get_outline(db, 1)}
    f = _file(db, None, status="Uploaded")
    rows = service.declare_file_chapters(db, f, 1, [ch[1], ch[2]])
    assert all(r.method == "pending" for r in rows)
    with pytest.raises(HTTPException):                   # not ready yet
        service.validate_generation_request(db, 1, 1, [ch[1]])

    f.extracted_text = "Chapter 1: Number Systems\n" + BODY * 2 + "Chapter 2: Boolean Algebra\n" + BODY
    f.status = "Completed"
    db.commit()
    service.segment_file(db, f.id)                       # what the upload task does after extraction
    assert [r.method for r in service.get_file_segments(db, f.id)] == ["heading", "heading"]
    assert len(service.validate_generation_request(db, 1, 1, [ch[1], ch[2]])) == 2


def test_unresolved_and_incomplete_chapters_are_refused_with_a_reason(db):
    service.save_outline(db, 1, STRUCTURE)
    service.approve_outline(db, 1)
    ch = {c.number: c.id for c in service.get_outline(db, 1)}
    f = _file(db, "Chapter 1: Number Systems\n" + BODY * 3)   # chapter 2 declared but never starts
    service.declare_file_chapters(db, f, 1, [ch[1], ch[2]])
    methods = {r.chapter_id: r.method for r in service.get_file_segments(db, f.id)}
    assert methods == {ch[1]: "heading", ch[2]: "unresolved"}
    with pytest.raises(HTTPException) as e:
        service.validate_generation_request(db, 1, 1, [ch[2]])
    assert "could not be found" in e.value.detail
    assert service.chapter_texts(db, 1, [ch[2]])[ch[2]] == ""

    g = _file(db, BODY)
    service.declare_file_chapters(db, g, 1, [ch[3]], complete=False)
    with pytest.raises(HTTPException) as e:
        service.validate_generation_request(db, 1, 1, [ch[3]])
    assert "not marked as the whole chapter" in e.value.detail


def test_chapter_set_is_frozen_once_content_exists_but_edits_are_allowed(db):
    service.save_outline(db, 1, STRUCTURE)
    service.approve_outline(db, 1)
    ch = {c.number: c.id for c in service.get_outline(db, 1)}
    service.declare_file_chapters(db, _file(db, BODY), 1, [ch[1]])

    renamed = [dict(STRUCTURE[0], title="Number Systems and Codes", topics=["Binary", "Octal"]), STRUCTURE[1], STRUCTURE[2]]
    out = service.save_outline(db, 1, renamed)
    assert out[0].title == "Number Systems and Codes" and [t.name for t in out[0].topics] == ["Binary", "Octal"]
    assert out[0].id == ch[1]                              # same row - the file's link survives
    assert service.outline_status(out) == "Draft"          # an edit has to be re-approved

    with pytest.raises(HTTPException) as e:
        service.save_outline(db, 1, STRUCTURE[:2])         # dropping chapter 3
    assert _code(e) == 409


def test_outline_without_uploads_can_be_replaced_freely(db):
    service.save_outline(db, 1, STRUCTURE)
    out = service.save_outline(db, 1, [{"number": 1, "title": "Only Chapter", "topics": ["A"]}])
    assert [c.title for c in out] == ["Only Chapter"]
