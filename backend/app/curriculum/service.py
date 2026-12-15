"""Database-side logic for the outline-first flow:

    1. outline uploaded            -> generate_outline_draft  (Chapter/Topic DRAFT)
    2. teacher reviews/edits       -> save_outline, approve_outline
    3. content PDF uploaded        -> declare_file_chapters   (which chapters is this?)
                                      segment_file            (where does each start?)
    4. teacher starts generation   -> validate_generation_request -> hierarchy_runner

Concept generation is gated on every step: no approved outline, no declared chapters,
or a chapter whose start could not be found in the PDF means no concepts for it.
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session, selectinload, defer

from app.curriculum.segmenter import ChapterRef, segment_text
from app.database.models import (
    FileChapterSegment, GraphBuildJobChapter, OutlineChapter, OutlineTopic, UploadedFile,
)

logger = logging.getLogger("conceptintel.curriculum")


def _bad(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


# ── outline ──────────────────────────────────────────────────────────────────

def get_outline(db: Session, catalog_id: int) -> List[OutlineChapter]:
    # Topics are loaded in the same call (one extra query for ALL chapters). Lazy-loading them cost one round
    # trip per chapter against the remote DB - ~13 extra queries for a 13-chapter outline.
    return (
        db.query(OutlineChapter).options(selectinload(OutlineChapter.topics))
        .filter(OutlineChapter.catalog_id == catalog_id)
        .order_by(OutlineChapter.number).all()
    )


def outline_status(chapters: List[OutlineChapter]) -> str:
    """"None" (no outline yet), "Draft" or "Approved"."""
    if not chapters:
        return "None"
    return "Approved" if all(c.status == "Approved" for c in chapters) else "Draft"


def serialize_outline(chapters: List[OutlineChapter]) -> List[Dict[str, Any]]:
    return [
        {"id": c.id, "number": c.number, "title": c.title, "status": c.status,
         "topics": [t.name for t in c.topics]}
        for c in chapters
    ]


def _chapter_ids(db: Session, catalog_id: int) -> List[int]:
    return [c.id for c in get_outline(db, catalog_id)]


def _outline_in_use(db: Session, catalog_id: int) -> bool:
    ids = _chapter_ids(db, catalog_id)
    if not ids:
        return False
    return bool(
        db.query(FileChapterSegment.id).filter(FileChapterSegment.chapter_id.in_(ids)).first()
        or db.query(GraphBuildJobChapter.id).filter(GraphBuildJobChapter.chapter_id.in_(ids)).first()
    )


def save_outline(
    db: Session, catalog_id: int, structure: List[Dict[str, Any]], source_file_id: Optional[int] = None,
) -> List[OutlineChapter]:
    """Writes a (sanitized) chapter/topic structure as the DRAFT outline.

    Once uploads or jobs reference the chapters, the chapter SET is frozen (deleting a
    chapter would orphan them): titles and topics can still be edited in place, but
    adding/removing chapters is refused. Any save returns the outline to Draft - the
    teacher re-approves what they changed."""
    existing = {c.number: c for c in get_outline(db, catalog_id)}
    new_numbers = {c["number"] for c in structure}
    if _outline_in_use(db, catalog_id) and set(existing) != new_numbers:
        raise _bad(
            status.HTTP_409_CONFLICT,
            "Content has already been uploaded against this outline's chapters, so chapters can't be "
            "added or removed. You can still rename chapters and edit their topics.",
        )
    for number, ch in list(existing.items()):
        if number not in new_numbers:
            db.delete(ch)
    db.flush()
    for item in structure:
        ch = existing.get(item["number"])
        if ch is None:
            ch = OutlineChapter(catalog_id=catalog_id, number=item["number"], title=item["title"])
            db.add(ch)
        ch.title = item["title"]
        ch.status = "Draft"
        if source_file_id is not None:
            ch.source_file_id = source_file_id
        ch.topics.clear()
        db.flush()
        for i, name in enumerate(item.get("topics") or []):
            ch.topics.append(OutlineTopic(order_index=i, name=name))
    db.commit()
    return get_outline(db, catalog_id)


def approve_outline(db: Session, catalog_id: int) -> List[OutlineChapter]:
    chapters = get_outline(db, catalog_id)
    if not chapters:
        raise _bad(status.HTTP_400_BAD_REQUEST, "There is no outline structure to approve yet.")
    for c in chapters:
        c.status = "Approved"
    db.commit()
    return chapters


def require_approved_outline(db: Session, catalog_id: int) -> List[OutlineChapter]:
    chapters = get_outline(db, catalog_id)
    if outline_status(chapters) != "Approved":
        raise _bad(
            status.HTTP_409_CONFLICT,
            "Review and approve the course outline's chapters and topics first - course content is "
            "assigned to those chapters.",
        )
    return chapters


# ── declaring + segmenting a file ────────────────────────────────────────────

def check_chapter_ids(db: Session, catalog_id: int, chapter_ids: List[int]) -> List[int]:
    """Validates a declaration BEFORE a file is stored: the outline must be approved
    and every id must belong to it. Returns the de-duplicated ids."""
    chapters = require_approved_outline(db, catalog_id)
    valid = {c.id for c in chapters}
    ids = list(dict.fromkeys(chapter_ids))
    if not ids:
        raise _bad(status.HTTP_400_BAD_REQUEST, "Pick at least one chapter this file covers.")
    unknown = [i for i in ids if i not in valid]
    if unknown:
        raise _bad(status.HTTP_400_BAD_REQUEST, f"Chapter id(s) {unknown} are not part of this course's outline.")
    return ids


def declare_file_chapters(
    db: Session, file: UploadedFile, catalog_id: int, chapter_ids: List[int], complete: bool = True,
    segment: bool = True,
) -> List[FileChapterSegment]:
    """Records which outline chapters `file` covers. `complete` is the teacher's
    confirmation that the file holds the WHOLE of each declared chapter; only complete
    chapters are used for concept generation. Replaces any earlier declaration."""
    if file.material_kind != "material":
        raise _bad(status.HTTP_400_BAD_REQUEST, "Only course material files can be assigned to chapters.")
    ids = check_chapter_ids(db, catalog_id, chapter_ids)

    # Read what is needed from `file` BEFORE the commit: commit expires it, and touching an expired attribute re-reads
    # the whole row - for a whole book that is millions of characters of text (9s over the database link).
    file_id, file_status = file.id, file.status
    db.query(FileChapterSegment).filter(FileChapterSegment.file_id == file_id).delete()
    rows = [FileChapterSegment(file_id=file_id, chapter_id=i, method="pending", complete=complete) for i in ids]
    db.add_all(rows)
    db.commit()
    # `segment=False` lets a web request return at once and find the chapters afterwards (see
    # segment_file_in_background): scanning a whole book is far too slow to do inside the click.
    if segment and file_status == "Completed":
        segment_file(db, file_id)
    return get_file_segments(db, file_id)


SEGMENTING: set = set()   # file ids whose chapter finding is running right now (so it is never started twice)


def segment_file_in_background(file_id: int) -> None:
    """Finds the chapter starts for a file from a background task, with its own database session. A failure
    leaves the segments "pending" (shown as such in the coverage view) instead of failing anything. Anything left
    "pending" (e.g. the server restarted mid-way) is picked up again by the next coverage request."""
    from app.database.connection import SessionLocal
    if file_id in SEGMENTING:
        return
    SEGMENTING.add(file_id)
    db = SessionLocal()
    try:
        segment_file(db, file_id)
    except Exception:
        logger.exception("Background chapter segmentation failed for file %s", file_id)
        db.rollback()
    finally:
        db.close()
        SEGMENTING.discard(file_id)


# ── AI chapter mapping as a background job ─────────────────────────────────────
# The AI step takes ~15s, so it runs as a job the page can leave and come back to (switching tabs must not lose
# it). Jobs live in this process's memory: a server restart drops them and the teacher simply runs it again.
MAP_JOBS: Dict[int, Dict[str, Any]] = {}
MAP_JOB_TTL_SECONDS = 2 * 60 * 60


def _prune_map_jobs() -> None:
    import time
    cutoff = time.time() - MAP_JOB_TTL_SECONDS
    for fid in [f for f, j in MAP_JOBS.items() if j["status"] != "running" and j["updated"] < cutoff]:
        MAP_JOBS.pop(fid, None)


def start_map_job(file: UploadedFile, catalog_id: int) -> Dict[str, Any]:
    """Marks a mapping job as running and returns it. The caller queues run_map_job. If one is already running
    for this file it is returned unchanged (a double click must not start a second AI call)."""
    import time
    _prune_map_jobs()
    # Refuse a file that is not ready before any job exists. Only the status is checked here: this runs inside the
    # click's request, and loading a whole book's text just for a yes/no took seconds. The job itself loads the text
    # and reports "no text" as its error.
    if file.material_kind != "material":
        raise _bad(status.HTTP_400_BAD_REQUEST, "Only course material files can be mapped to chapters.")
    if file.status != "Completed":
        raise _bad(status.HTTP_409_CONFLICT, "This file has not finished processing yet.")
    job = MAP_JOBS.get(file.id)
    if job and job["status"] == "running":
        return job
    job = {"status": "running", "result": None, "error": None, "course_id": file.course_id, "started": time.time(),
           "updated": time.time(), "catalog_id": catalog_id}
    MAP_JOBS[file.id] = job
    return job


def run_map_job(file_id: int) -> None:
    import time
    from app.database.connection import SessionLocal
    job = MAP_JOBS.get(file_id)
    if not job:
        return
    db = SessionLocal()
    try:
        file = db.query(UploadedFile).filter(UploadedFile.id == file_id).first()
        job["result"] = propose_book_mapping(db, file, job["catalog_id"])
        job["status"] = "done"
    except Exception as e:
        logger.exception("Chapter mapping job failed for file %s", file_id)
        job["status"], job["error"] = "error", getattr(e, "detail", None) or "The AI could not map this book. Try again."
    finally:
        job["updated"] = time.time()
        db.close()


def map_jobs_for_course(course_id: int) -> Dict[int, Dict[str, Any]]:
    return {fid: {"status": j["status"], "result": j["result"], "error": j["error"]}
            for fid, j in MAP_JOBS.items() if j["course_id"] == course_id}


def segment_file(db: Session, file_id: int) -> List[FileChapterSegment]:
    """Finds where each declared chapter sits in the file's extracted text. Safe to call
    repeatedly; a no-op for a file with no declaration or no text yet."""
    file = db.query(UploadedFile).filter(UploadedFile.id == file_id).first()
    rows = get_file_segments(db, file_id)
    if not file or not rows or not file.extracted_text:
        return rows
    if any(r.method == "mapped" for r in rows):   # the teacher confirmed this mapping; never overwrite it
        return rows
    chapter_by_id = {c.id: c for c in db.query(OutlineChapter).filter(
        OutlineChapter.id.in_([r.chapter_id for r in rows])).all()}
    refs = [ChapterRef(id=c.id, number=c.number, title=c.title) for c in chapter_by_id.values()]
    for seg in segment_text(file.extracted_text, refs):
        row = next(r for r in rows if r.chapter_id == seg.chapter_id)
        row.start_char, row.end_char, row.method = seg.start_char, seg.end_char, seg.method
    _reject_toc_segments(rows, len(file.extracted_text))
    db.commit()
    unresolved = [chapter_by_id[r.chapter_id].number for r in rows if r.method == "unresolved"]
    if unresolved:
        logger.warning("File %s: could not find the start of chapter(s) %s", file_id, unresolved)
    return rows


# Segment methods whose start/end are trustworthy enough to generate from. "mapped" = the teacher confirmed an
# AI-suggested match between an outline chapter and a chapter of a whole-book PDF (see book_chapters.py).
READY_METHODS = ("heading", "whole_file", "mapped")
MIN_REAL_CHAPTER_CHARS = 1500
MIN_BOOK_CHARS = 100_000
TOC_ZONE_FRACTION = 0.05


def _reject_toc_segments(rows, text_len: int) -> None:
    """A real chapter is pages long. In a whole-book PDF the table of contents lists every chapter title a few
    hundred characters apart, so a heading match inside it yields a "chapter" of ~500 characters, and the last one
    would swallow the rest of the book. Those matches are table-of-contents lines, not chapters: mark them
    unresolved so nothing is generated from them (the teacher sees "start not found" instead of garbage)."""
    found = sorted((r for r in rows if r.method == "heading" and r.start_char is not None), key=lambda r: r.start_char)
    if len(found) < 2 or text_len < MIN_BOOK_CHARS:   # a short file is not a book with a table of contents
        return
    bad = {r.chapter_id for r in found if (r.end_char - r.start_char) < MIN_REAL_CHAPTER_CHARS}
    if bad:
        # The final match in a TOC run has no short neighbour after it - it runs to the end of the book - but it
        # starts right where a rejected one ended, inside the front-matter zone.
        for r in found:
            if r.chapter_id not in bad and r.start_char < text_len * TOC_ZONE_FRACTION and any(
                    x.chapter_id in bad and x.end_char == r.start_char for x in found):
                bad.add(r.chapter_id)
    for r in rows:
        if r.chapter_id in bad:
            r.method, r.start_char, r.end_char = "unresolved", None, None


def _file_for_mapping(file: UploadedFile) -> str:
    if file.material_kind != "material":
        raise _bad(status.HTTP_400_BAD_REQUEST, "Only course material files can be mapped to chapters.")
    if file.status != "Completed" or not file.extracted_text:
        raise _bad(status.HTTP_409_CONFLICT, "This file has not finished processing yet.")
    return file.extracted_text


def propose_book_mapping(db: Session, file: UploadedFile, catalog_id: int) -> Dict[str, Any]:
    """Step 1 of mapping a whole-book PDF: the book's own chapters plus the AI's suggested match for each outline
    chapter. Nothing is saved; the teacher reviews it (confirm_book_mapping saves their answer)."""
    from app.curriculum.book_chapters import find_book_chapters, propose_mapping
    text = _file_for_mapping(file)
    chapters = require_approved_outline(db, catalog_id)
    book = find_book_chapters(text)
    outline = [{"id": c.id, "number": c.number, "title": c.title, "topics": [t.name for t in c.topics]} for c in chapters]
    suggestion = propose_mapping(outline, book)
    return {
        "book_chapters": [{"number": b.number, "title": b.title, "start_char": b.start_char,
                           "chars": b.end_char - b.start_char} for b in book],
        "mapping": [{"chapter_id": c["id"], "number": c["number"], "title": c["title"],
                     "book_chapters": suggestion.get(c["id"], [])} for c in outline],
    }


def confirm_book_mapping(db: Session, file: UploadedFile, catalog_id: int,
                         mapping: Dict[int, List[int]]) -> List[FileChapterSegment]:
    """Step 2: saves the teacher's confirmed mapping {outline chapter id: [book chapter numbers]} (empty = not in
    this book; several = the outline chapter spans several book chapters). The book's chapter positions are
    recomputed here from the file's own text (never taken from the client)."""
    from app.curriculum.book_chapters import find_book_chapters, ranges_for
    text = _file_for_mapping(file)
    ids = check_chapter_ids(db, catalog_id, list(mapping.keys()))
    chapters = find_book_chapters(text)
    known = {b.number for b in chapters}
    bad = sorted({n for nums in mapping.values() for n in nums if n not in known})
    if bad:
        raise _bad(status.HTTP_400_BAD_REQUEST, f"This book has no chapter {bad}.")
    file_id = file.id   # read before the commit expires `file` (touching it afterwards re-reads the book's whole text)
    db.query(FileChapterSegment).filter(FileChapterSegment.file_id == file_id).delete()
    rows = []
    for cid in ids:
        spans = ranges_for(chapters, mapping[cid])
        if not spans:
            rows.append(FileChapterSegment(file_id=file_id, chapter_id=cid, complete=True, method="unresolved"))
        for start, end in spans:
            rows.append(FileChapterSegment(file_id=file_id, chapter_id=cid, complete=True, method="mapped",
                                           start_char=start, end_char=end))
    db.add_all(rows)
    db.commit()
    MAP_JOBS.pop(file_id, None)   # the proposal has been acted on
    return get_file_segments(db, file_id)


def get_file_segments(db: Session, file_id: int) -> List[FileChapterSegment]:
    return (
        db.query(FileChapterSegment).filter(FileChapterSegment.file_id == file_id)
        .order_by(FileChapterSegment.chapter_id).all()
    )


# ── coverage + generation gate ───────────────────────────────────────────────

def chapter_coverage(db: Session, course_id: int, catalog_id: int) -> List[Dict[str, Any]]:
    """For each outline chapter: which of THIS course's files cover it and whether the
    chapter's text could be located. `ready` = at least one complete, located segment
    in a fully-processed file - the only state that allows concept generation."""
    out = []
    chapters = get_outline(db, catalog_id)
    # ONE query for every chapter's files (it used to be one query per chapter).
    by_chapter: Dict[int, list] = {}
    if chapters:
        for s, f in (
            db.query(FileChapterSegment, UploadedFile)
            .join(UploadedFile, UploadedFile.id == FileChapterSegment.file_id)
            # The extracted text of a whole book is millions of characters and one copy came back PER CHAPTER (13
            # copies over the database link = 40-60s). Coverage only needs the file's name and status.
            .options(defer(UploadedFile.extracted_text))
            .filter(FileChapterSegment.chapter_id.in_([c.id for c in chapters]), UploadedFile.course_id == course_id)
            .all()
        ):
            by_chapter.setdefault(s.chapter_id, []).append((s, f))
    for ch in chapters:
        files = list({
            f.id: {"file_id": f.id, "filename": f.filename, "method": s.method, "complete": s.complete,
                   "file_status": f.status}
            for s, f in by_chapter.get(ch.id, [])    # a chapter mapped onto several ranges of one file lists it once
        }.values())
        ready = any(
            f["method"] in READY_METHODS and f["complete"] and f["file_status"] == "Completed"
            for f in files
        )
        out.append({"chapter_id": ch.id, "number": ch.number, "title": ch.title, "ready": ready, "files": files})
    return out


def validate_generation_request(db: Session, course_id: int, catalog_id: int, chapter_ids: List[int]) -> List[OutlineChapter]:
    """Returns the selected chapters (outline order) or raises a 4xx explaining exactly
    what is missing. Concepts are only generated for chapters that pass."""
    chapters = require_approved_outline(db, catalog_id)
    by_id = {c.id: c for c in chapters}
    ids = list(dict.fromkeys(chapter_ids))
    if not ids:
        raise _bad(status.HTTP_400_BAD_REQUEST, "Choose at least one chapter to generate concepts for.")
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        raise _bad(status.HTTP_400_BAD_REQUEST, f"Chapter id(s) {unknown} are not part of this course's outline.")
    coverage = {c["chapter_id"]: c for c in chapter_coverage(db, course_id, catalog_id)}
    problems = []
    for i in ids:
        cov = coverage[i]
        if cov["ready"]:
            continue
        if not cov["files"]:
            problems.append(f"Chapter {cov['number']} ({cov['title']}): no content uploaded for it")
        elif any(f["method"] == "unresolved" for f in cov["files"]):
            problems.append(f"Chapter {cov['number']} ({cov['title']}): its start could not be found in the uploaded PDF")
        elif not all(f["complete"] for f in cov["files"]):
            problems.append(f"Chapter {cov['number']} ({cov['title']}): the upload is not marked as the whole chapter")
        else:
            problems.append(f"Chapter {cov['number']} ({cov['title']}): its file has not finished processing")
    if problems:
        raise _bad(
            status.HTTP_400_BAD_REQUEST,
            "Concepts can only be generated from complete chapters. " + "; ".join(problems) + ".",
        )
    return sorted((by_id[i] for i in ids), key=lambda c: c.number)


def chapter_texts(db: Session, course_id: int, chapter_ids: List[int]) -> Dict[int, str]:
    """{chapter_id: text} - the located text of each chapter, joined across files."""
    texts: Dict[int, List[str]] = {i: [] for i in chapter_ids}
    rows = (
        db.query(FileChapterSegment, UploadedFile)
        .join(UploadedFile, UploadedFile.id == FileChapterSegment.file_id)
        .filter(
            FileChapterSegment.chapter_id.in_(chapter_ids), UploadedFile.course_id == course_id,
            UploadedFile.status == "Completed", FileChapterSegment.complete.is_(True),
            FileChapterSegment.method.in_(READY_METHODS),
        ).all()
    )
    for seg, f in sorted(rows, key=lambda r: (r[0].file_id, r[0].start_char or 0)):
        if f.extracted_text and seg.start_char is not None and seg.end_char is not None:
            texts[seg.chapter_id].append(f.extracted_text[seg.start_char:seg.end_char])
    return {i: "\n\n".join(parts) for i, parts in texts.items()}
