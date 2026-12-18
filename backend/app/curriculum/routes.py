# Outline-first curriculum API: parse the university outline into chapters/topics, let a
# teacher review and approve them, assign uploaded PDFs to chapters, and start
# chapter-aware concept generation. See app/curriculum/service.py for the flow.
import logging
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session, defer

from app.auth.routes import get_current_teacher, get_current_user
from app.courses.access import assert_course_access
from app.curriculum import service, teacher_tools
from app.curriculum.outline_parser import parse_outline_structure, sanitize_structure
from app.curriculum.runner import run_hierarchy_job
from app.database.connection import get_db
from app.database.models import Course, GraphBuildJob, GraphBuildJobChapter, GraphRevision, UploadedFile, User
from app.knowledge_graph.services import neo4j_service

logger = logging.getLogger("conceptintel.curriculum")

router = APIRouter(prefix="/curriculum", tags=["Curriculum"])

# Job statuses meaning a run is still active (same set the flat pipeline uses).
NON_TERMINAL_STATUSES = ("Queued", "ExtractingText", "CleaningAndStructuring", "Diffing",
                         "AwaitingTeacherReview", "AwaitingCoordinatorApproval")


class OutlineChapterIn(BaseModel):
    title: str
    topics: List[str] = []


class OutlineIn(BaseModel):
    chapters: List[OutlineChapterIn]  # in outline order; numbered 1..n by position


class DeclareChaptersIn(BaseModel):
    chapter_ids: List[int]
    # The teacher's confirmation that the file contains the WHOLE of each chapter.
    complete: bool = True


class GenerateIn(BaseModel):
    chapter_ids: List[int]
    teacher_notes: Optional[str] = None


def _teacher_course(db: Session, course_id: int, teacher: User) -> Course:
    course = db.query(Course).filter(Course.id == course_id, Course.teacher_id == teacher.id).first()
    if not course:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found or you are not the instructor.")
    return course


def _catalog_id(course: Course) -> int:
    if course.catalog_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This course is not linked to a catalog course, so it has no shared outline yet.",
        )
    return course.catalog_id


def _outline_response(db: Session, catalog_id: int) -> dict:
    chapters = service.get_outline(db, catalog_id)
    return {"status": service.outline_status(chapters), "chapters": service.serialize_outline(chapters)}


# UI→API: CurriculumPanel.tsx · "Refresh" button (load) → curriculumService.getOutline
@router.get("/{course_id}/outline")
def get_outline(course_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The chapter/topic structure and whether it is None / Draft / Approved."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found.")
    assert_course_access(db, course, user)
    if course.catalog_id is None:
        return {"status": "None", "chapters": []}
    return _outline_response(db, course.catalog_id)


# UI→API: CurriculumPanel.tsx · "None'" button (handleGenerateOutline) → curriculumService.generateOutline
@router.post("/{course_id}/outline/generate")
def generate_outline(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """Step 1: reads the uploaded course outline and proposes chapters + topics as a DRAFT."""
    course = _teacher_course(db, course_id, teacher)
    catalog_id = _catalog_id(course)
    files = db.query(UploadedFile).filter(
        UploadedFile.course_id == course_id, UploadedFile.status == "Completed",
        UploadedFile.material_kind == "outline",
    ).order_by(UploadedFile.id).all()
    text = "\n\n".join(f.extracted_text for f in files if f.extracted_text)
    if not text.strip():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Upload the course outline (as 'outline') and wait for it to finish processing first.",
        )
    try:
        structure = parse_outline_structure(text)
    except RuntimeError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e))
    if not structure:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "No chapters or topics could be found in the outline. You can add them by hand.",
        )
    service.save_outline(db, catalog_id, structure, source_file_id=files[0].id)
    return _outline_response(db, catalog_id)


# UI→API: CurriculumPanel.tsx · "Approve structure" button (handleApprove) → curriculumService.saveOutline
# UI→API: CurriculumPanel.tsx · "Save changes" button (handleSave) → curriculumService.saveOutline
@router.put("/{course_id}/outline")
def edit_outline(course_id: int, body: OutlineIn, db: Session = Depends(get_db),
                 teacher: User = Depends(get_current_teacher)):
    """Step 2: the teacher's corrected structure. Returns the outline to Draft."""
    course = _teacher_course(db, course_id, teacher)
    catalog_id = _catalog_id(course)
    structure = sanitize_structure({"chapters": [c.model_dump() for c in body.chapters]})
    if not structure:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The outline needs at least one chapter with a title.")
    service.save_outline(db, catalog_id, structure)
    return _outline_response(db, catalog_id)


# UI→API: CurriculumPanel.tsx · "Approve structure" button (handleApprove) → curriculumService.approveOutline
@router.post("/{course_id}/outline/approve")
def approve_outline(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """Step 2: confirms the structure. Content can only be uploaded against an approved outline."""
    course = _teacher_course(db, course_id, teacher)
    catalog_id = _catalog_id(course)
    service.approve_outline(db, catalog_id)
    return _outline_response(db, catalog_id)


@router.post("/files/{file_id}/chapters")
def declare_chapters(file_id: int, body: DeclareChaptersIn, background_tasks: BackgroundTasks,
                     db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """Step 3: say which chapters an uploaded file covers. One chapter = the file is that
    chapter; several = the file is scanned for where each one starts."""
    # defer(): a whole book's text is millions of characters and this request does not need it (the background task
    # that finds the chapters loads it itself) - loading it here added ~4s to every click.
    file = db.query(UploadedFile).options(defer(UploadedFile.extracted_text)).filter(UploadedFile.id == file_id).first()
    if not file:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.")
    course = _teacher_course(db, file.course_id, teacher)
    fid, completed = file.id, file.status == "Completed"    # read before the commit expires `file` (see service)
    rows = service.declare_file_chapters(db, file, _catalog_id(course), body.chapter_ids, body.complete, segment=False)
    if completed:    # segment_file does nothing for a file that has no text
        background_tasks.add_task(service.segment_file_in_background, fid)
    return {"file_id": fid, "segments": [_segment_json(r) for r in rows]}


class ConfirmMappingIn(BaseModel):
    # One entry per outline chapter: {chapter_id, book_chapters: [numbers]} - empty = "this book doesn't cover it".
    mapping: List[dict]


# UI→API: CurriculumPanel.tsx · "Find chapters with AI" button (handleProposeMap) → curriculumService.proposeBookMapping
@router.post("/files/{file_id}/chapter-map")
def propose_chapter_map(file_id: int, background_tasks: BackgroundTasks, db: Session = Depends(get_db),
                        teacher: User = Depends(get_current_teacher)):
    """Whole-book PDFs: starts a background job that finds the book's own chapters and suggests which one matches
    each outline chapter. Saves nothing - read the result from GET /{course_id}/chapter-maps, then confirm."""
    file = db.query(UploadedFile).options(defer(UploadedFile.extracted_text)).filter(UploadedFile.id == file_id).first()
    if not file:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.")
    course = _teacher_course(db, file.course_id, teacher)
    already = file.id in service.MAP_JOBS and service.MAP_JOBS[file.id]["status"] == "running"
    service.start_map_job(file, _catalog_id(course))
    if not already:
        background_tasks.add_task(service.run_map_job, file.id)
    return {"file_id": file.id, "status": "running"}


# UI→API: CurriculumPanel.tsx · mount + poll while a mapping runs → curriculumService.getMapJobs
@router.get("/{course_id}/chapter-maps")
def get_chapter_map_jobs(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """Every AI mapping job of this course (running / done / error) - the page reattaches to these after the
    teacher switches tabs."""
    _teacher_course(db, course_id, teacher)
    return {"jobs": {str(fid): j for fid, j in service.map_jobs_for_course(course_id).items()}}


# UI→API: CurriculumPanel.tsx · "Cancel" button (handleCancelMap) → curriculumService.dismissMapJob
@router.delete("/files/{file_id}/chapter-map")
def dismiss_chapter_map(file_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    file = db.query(UploadedFile).filter(UploadedFile.id == file_id).first()
    if not file:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.")
    _teacher_course(db, file.course_id, teacher)
    job = service.MAP_JOBS.get(file.id)
    if job and job["status"] != "running":
        service.MAP_JOBS.pop(file.id, None)
    return {"ok": True}


# UI→API: CurriculumPanel.tsx · "Confirm mapping" button (handleConfirmMap) → curriculumService.confirmBookMapping
@router.post("/files/{file_id}/chapter-map/confirm")
def confirm_chapter_map(file_id: int, body: ConfirmMappingIn, db: Session = Depends(get_db),
                        teacher: User = Depends(get_current_teacher)):
    file = db.query(UploadedFile).filter(UploadedFile.id == file_id).first()
    if not file:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.")
    course = _teacher_course(db, file.course_id, teacher)
    try:
        mapping = {}
        for m in body.mapping:
            nums = m.get("book_chapters")
            if nums is None:      # tolerate the single-number form
                nums = [m["book_chapter"]] if m.get("book_chapter") is not None else []
            mapping[int(m["chapter_id"])] = sorted({int(n) for n in nums})
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Each mapping entry needs chapter_id and book_chapter.")
    fid = file.id
    rows = service.confirm_book_mapping(db, file, _catalog_id(course), mapping)
    return {"file_id": fid, "segments": [_segment_json(r) for r in rows]}


def _segment_json(r) -> dict:
    return {"chapter_id": r.chapter_id, "method": r.method, "complete": r.complete,
            "start_char": r.start_char, "end_char": r.end_char}


# UI→API: CurriculumPanel.tsx · "Approve structure" button (handleApprove) → curriculumService.getCoverage
# UI→API: CurriculumPanel.tsx · "Refresh" button (load) → curriculumService.getCoverage
@router.get("/{course_id}/coverage")
def get_coverage(course_id: int, background_tasks: BackgroundTasks, db: Session = Depends(get_db),
                 teacher: User = Depends(get_current_teacher)):
    """Per chapter: uploaded files, whether the chapter was located, and whether it is `ready`."""
    course = _teacher_course(db, course_id, teacher)
    chapters = service.chapter_coverage(db, course_id, _catalog_id(course))
    # A finished file whose chapters are still "pending" lost its background task (e.g. the server restarted while it
    # ran). Restart it here so the page does not wait forever; a no-op when it is already running.
    stuck = {f["file_id"] for c in chapters for f in c["files"]
             if f["method"] == "pending" and f["file_status"] == "Completed"}
    for fid in stuck - service.SEGMENTING:
        background_tasks.add_task(service.segment_file_in_background, fid)
    return {"chapters": chapters}


GRAPH_DB_DOWN_MESSAGE = (
    "The concept graph database (Neo4j) can't be reached right now, so nothing was started. "
    "Your uploaded files and chapter assignments are safe. Check your internet connection and try "
    "again in a minute; if it keeps happening, the free Neo4j instance may be paused."
)


# UI→API: CurriculumPanel.tsx · "Generate concepts for" button (handleGenerate) → curriculumService.generate
@router.post("/{course_id}/generate", status_code=status.HTTP_202_ACCEPTED)
def generate_concepts(course_id: int, body: GenerateIn, background_tasks: BackgroundTasks,
                      db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """Step 4: generates topics' concepts for the chosen chapters only. The result is a
    revision that goes through the usual teacher review and coordinator approval."""
    course = _teacher_course(db, course_id, teacher)
    catalog_id = _catalog_id(course)
    chapters = service.validate_generation_request(db, course_id, catalog_id, body.chapter_ids)

    # A run reads the existing graph before spending any AI calls. Check that now, so an unreachable
    # graph database gives an instant, readable answer instead of a failed job a minute later.
    if not neo4j_service.is_available():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, GRAPH_DB_DOWN_MESSAGE)

    active = db.query(GraphBuildJob).filter(
        GraphBuildJob.course_id == course_id, GraphBuildJob.status.in_(NON_TERMINAL_STATUSES)).first()
    if active:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"A pipeline run (job #{active.id}, status '{active.status}') is already in progress for "
            "this course. Wait for it to finish, or review/reject it, before starting another.",
        )
    job = GraphBuildJob(catalog_id=catalog_id, course_id=course_id, triggered_by_teacher_id=teacher.id,
                        teacher_notes=body.teacher_notes, status="Queued")
    db.add(job)
    db.flush()
    db.add_all(GraphBuildJobChapter(job_id=job.id, chapter_id=c.id) for c in chapters)
    db.commit()
    background_tasks.add_task(_run_safely, job.id)
    return {"job_id": job.id, "status": job.status, "chapters": [c.number for c in chapters]}


def _run_safely(job_id: int) -> None:
    try:
        run_hierarchy_job(job_id)
    except Exception:  # the runner already marked the job Failed and logged why
        pass


# UI→API: ChapterHierarchyTree.tsx · (module level)() → curriculumService.getHierarchy
# UI→API: QuestionBank.tsx · load() → curriculumService.getHierarchy
@router.get("/{course_id}/hierarchy")
def get_hierarchy(course_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Approved chapters -> topics -> concepts (with each chapter's context) from the graph."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found.")
    assert_course_access(db, course, user)
    if course.catalog_id is None:
        return {"chapters": []}
    try:
        return {"chapters": neo4j_service.get_catalog_hierarchy(course.catalog_id, strict=True)}
    except ConnectionError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, GRAPH_DB_DOWN_MESSAGE)


# UI→API: ConceptCoverageReport.tsx · (module level)() → curriculumService.getConceptCoverage
@router.get("/{course_id}/concept-coverage")
def get_concept_coverage(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """What the approved graph still lacks, per outline chapter (topics with no concepts, chapters with no
    concepts yet, concepts with no book passage). Read-only; no AI calls."""
    course = _teacher_course(db, course_id, teacher)
    catalog_id = _catalog_id(course)
    try:
        hierarchy = neo4j_service.get_catalog_hierarchy(catalog_id, strict=True)
    except ConnectionError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, GRAPH_DB_DOWN_MESSAGE)
    outline = [{"number": ch["number"], "title": ch["title"], "topics": ch["topics"]}
               for ch in service.serialize_outline(service.get_outline(db, catalog_id))]
    return teacher_tools.concept_coverage(hierarchy, service.chapter_coverage(db, course_id, catalog_id), outline)


# UI→API: ConceptCoverageReport.tsx · "Check against course guide" button → curriculumService.checkGuideCoverage
@router.post("/{course_id}/guide-coverage")
def check_guide_coverage(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """Compares the uploaded course guide/outline with the approved concepts and lists the guide topics that have
    no concept. One AI call; the teacher clicks the button, so it never runs by itself."""
    course = _teacher_course(db, course_id, teacher)
    catalog_id = _catalog_id(course)
    files = db.query(UploadedFile).filter(
        UploadedFile.course_id == course_id, UploadedFile.status == "Completed",
        UploadedFile.material_kind == "outline").order_by(UploadedFile.id).all()
    text = "\n\n".join(f.extracted_text for f in files if f.extracted_text)
    if not text.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Upload the course guide (as 'outline') and wait for it to finish processing first.")
    try:
        hierarchy = neo4j_service.get_catalog_hierarchy(catalog_id, strict=True)
    except ConnectionError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, GRAPH_DB_DOWN_MESSAGE)
    names = [c["name"] for ch in hierarchy for t in ch["topics"] for c in t["concepts"]]
    if not names:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "There are no approved concepts to compare yet.")

    def compare(guide: str, concept_names):
        from app.curriculum.llm import call_json
        data = call_json(teacher_tools.GUIDE_PROMPT, "COURSE GUIDE:\n" + guide + "\n\nCONCEPTS:\n" + "; ".join(concept_names),
                         max_tokens=4000)
        rows = data.get("topics") if isinstance(data, dict) else None
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    try:
        return teacher_tools.guide_coverage(text, names, compare)
    except RuntimeError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e))


# UI→API: ConceptCoverageReport.tsx · "Download rating sheet" button → curriculumService.downloadRatingSheet
@router.get("/{course_id}/rating-sheet.csv")
def download_rating_sheet(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """A CSV of every approved concept with blank rating columns, for measuring how good the concepts are."""
    course = _teacher_course(db, course_id, teacher)
    try:
        hierarchy = neo4j_service.get_catalog_hierarchy(_catalog_id(course), strict=True)
    except ConnectionError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, GRAPH_DB_DOWN_MESSAGE)
    return Response(
        teacher_tools.rating_sheet_csv(hierarchy), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="concept-rating-sheet-course-{course_id}.csv"'},
    )


# UI→API: ConceptCoverageReport.tsx · "Clear failed runs" button → curriculumService.clearFailedRuns
@router.delete("/{course_id}/failed-runs")
def clear_failed_runs(course_id: int, db: Session = Depends(get_db), teacher: User = Depends(get_current_teacher)):
    """Removes this course's runs that FAILED (they produced nothing) so the page stops listing them. Runs that
    are active, awaiting review, merged or rejected, and any run that has a revision, are never touched."""
    _teacher_course(db, course_id, teacher)
    has_revision = db.query(GraphRevision.job_id)
    jobs = db.query(GraphBuildJob).filter(
        GraphBuildJob.course_id == course_id, GraphBuildJob.status == "Failed",
        ~GraphBuildJob.id.in_(has_revision)).all()
    ids = [j.id for j in jobs]
    if ids:
        db.query(GraphBuildJobChapter).filter(GraphBuildJobChapter.job_id.in_(ids)).delete(synchronize_session=False)
        db.query(GraphBuildJob).filter(GraphBuildJob.id.in_(ids)).delete(synchronize_session=False)
        db.commit()
    return {"removed": len(ids)}
