"""One-off generation source documents (mounted under /courses).

Endpoints:
  POST /courses/{course_id}/content/extract-source - extract text from an uploaded document for use as a generation source (not stored)
"""
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404
from app.database.connection import get_db
from app.database.models import User
from app.auth.routes import get_current_teacher
from app.rag.validation import validate_file_content
from app.upload.services import extract_text_from_file

router = APIRouter()

# A one-off generation source, not course material - so the limits are tighter than
# the 25MB upload cap. Anything past MAX_SOURCE_CHARS would be truncated by the model
# anyway; truncating here means we can tell the teacher it happened.
# Limits for a one-off generation source document (tighter than the normal upload cap).
SOURCE_EXTENSIONS = {".pdf", ".docx", ".pptx", ".ppt", ".txt"}
MAX_SOURCE_BYTES = 5 * 1024 * 1024
MAX_SOURCE_CHARS = 20000


# UI→API: ContentGeneration.tsx · handleSourceFile() → contentGenerationService.extractSource
@router.post("/{course_id}/content/extract-source", status_code=status.HTTP_200_OK)
def extract_source_text(
    course_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Pulls the text out of a document a teacher wants to generate from, without
    adding it to the course.

    Deliberately NOT an upload: this file is a one-off source for a single generation,
    not course material. Storing it would put it in the RAG index, in the files list,
    and in the concept-extraction corpus - none of which the teacher asked for by
    dropping a worksheet into a generate dialog. The extracted text goes back to the
    client, rides along in the generation request, and is never persisted anywhere but
    that job's own record.
    """
    course = _get_course_or_404(db, course_id)
    if course.teacher_id != current_teacher.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not the instructor of this course.")

    extension = Path(file.filename or "").suffix.lower()
    if extension not in SOURCE_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type. Use one of: {', '.join(sorted(SOURCE_EXTENSIONS))}",
        )

    content = file.file.read()
    if len(content) > MAX_SOURCE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File exceeds the {MAX_SOURCE_BYTES // (1024 * 1024)}MB limit for a generation source.",
        )
    try:
        validate_file_content(content, extension)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    # extract_text_from_file dispatches on extension and needs a real path (PDFs and
    # images go through PyMuPDF/EasyOCR), so the bytes land in a temp file that is
    # deleted before this returns.
    with tempfile.NamedTemporaryFile(delete=False, suffix=extension) as tmp:
        tmp.write(content)
        tmp_path = Path(tmp.name)
    try:
        text, used_ocr = extract_text_from_file(tmp_path, extension.lstrip("."))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Could not read that file: {e}",
        )
    finally:
        tmp_path.unlink(missing_ok=True)

    text = (text or "").strip()
    if len(text) < 40:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Almost no text could be read from that file. If it's a scanned "
                "document, the OCR pass found nothing usable."
            ),
        )

    truncated = len(text) > MAX_SOURCE_CHARS
    return {
        "filename": file.filename,
        "characters": len(text),
        "truncated": truncated,
        "used_ocr": used_ocr,
        "source_text": text[:MAX_SOURCE_CHARS],
    }
