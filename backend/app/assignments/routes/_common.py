"""Shared constants and small helpers used by every assignments route module.

No endpoints live here. Covers: upload validation limits, the grading-lock and
rubric tolerances, ownership/lookup guards (teacher-owns-assignment, submission
lookup), deadline/enrolment helpers, and the course-concept / course-material
retrieval helpers shared by rubric drafting and AI grading.
"""
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.database.models import Assignment, AssignmentSubmission, Enrollment
from app.knowledge_graph.services import neo4j_service
from app.upload.services import get_content_type

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".txt", ".zip", ".jpg", ".jpeg", ".png",
                        # source code and notebooks (read as text), plus data/markdown a student may hand in
                        ".md", ".csv", ".xlsx", ".html", ".htm", ".py", ".java", ".c", ".cpp", ".h", ".hpp", ".cs",
                        ".js", ".ts", ".jsx", ".tsx", ".sql", ".sh", ".php", ".go", ".rs", ".kt", ".swift", ".r",
                        ".m", ".css", ".json", ".xml", ".yaml", ".yml", ".ipynb"}
MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB
MAX_TEXT_SUBMISSION_CHARS = 50_000  # typed answers; ~10k words is plenty for any assignment
# How long a grading lock is honored before being treated as abandoned (e.g. the
# process crashed mid-grade) rather than wedging the submission un-gradeable
# forever. Generous relative to grading_service's own worst case (3 attempts x
# 60s timeout each).
GRADING_LOCK_TIMEOUT_SECONDS = 200
# Tolerance for "does this rubric's criteria sum to the assignment's points" -
# floats accumulate small rounding error even when nothing is actually wrong.
RUBRIC_SUM_TOLERANCE = 0.5


def _read_and_validate_upload(file: UploadFile) -> tuple[bytes, str, str]:
    """Check the file extension and 25MB limit; return (bytes, extension, safe filename)."""
    extension = Path(file.filename).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type. Supported formats: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )
    content = file.file.read()
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File exceeds the 25MB size limit.")
    return content, extension, Path(file.filename).name


def _is_past_due(assignment: Assignment) -> bool:
    return bool(assignment.due_date and datetime.utcnow() > assignment.due_date)


def _active_student_ids(db: Session, course_id: int) -> list[int]:
    return [e.student_id for e in db.query(Enrollment).filter(
        Enrollment.course_id == course_id, Enrollment.status == "Active").all()]


def _get_owned_assignment(db: Session, course_id: int, assignment_id: int, teacher_id: int) -> Assignment:
    """Load an assignment in this course and require that this teacher owns it."""
    assignment = (
        db.query(Assignment)
        .filter(Assignment.id == assignment_id, Assignment.course_id == course_id)
        .first()
    )
    if not assignment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assignment not found")
    if assignment.teacher_id != teacher_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only manage your own assignments.")
    return assignment


def _get_submission_or_404(assignment: Assignment, submission_id: int) -> AssignmentSubmission:
    """Find a submission within an assignment or raise a 404."""
    submission = next((s for s in assignment.submissions if s.id == submission_id), None)
    if not submission:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")
    return submission


def _reset_grade_fields(submission: AssignmentSubmission) -> None:
    """Drop the grade, feedback, rubric breakdown and any pending AI draft (the
    caller sets grade_status and anything else specific to its situation)."""
    submission.grade = None
    submission.feedback = None
    submission.rubric_scores_json = None
    submission.pending_result_json = None


def _catalog_concepts(course) -> list[dict]:
    """The course catalog's knowledge-graph concepts as {name, description} dicts
    (empty when the course has no catalog)."""
    if not course.catalog_id:
        return []
    graph = neo4j_service.get_catalog_graph(course.catalog_id)
    return [{"name": n["name"], "description": n.get("description") or ""} for n in graph.get("nodes", [])]


def _retrieve_course_material(db: Session, course_id: int, assignment: Assignment, failure_context: str) -> str:
    """Best-effort RAG excerpts from what the course actually taught about the
    assignment topic ("" when there is no material or retrieval fails)."""
    try:
        from app.rag.retrieval import retrieve, format_excerpts
        hits = retrieve(db, course_id, f"{assignment.title}. {assignment.description or ''}", top_k=6)
        return format_excerpts(hits)
    except Exception as e:
        print(f"Warning: retrieval failed {failure_context}: {str(e)}")
        return ""


def _file_download_response(content: bytes, filename: str) -> Response:
    """Attachment-style download response with the content type guessed from the filename."""
    return Response(
        content=content, media_type=get_content_type(Path(filename).suffix),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
