"""File processing: the background task that extracts text and runs RAG ingestion, plus the manual re-run:
  POST /files/{id}/process - owner re-runs text extraction and RAG ingestion
process_uploaded_file_task is queued by upload, replace and re-process (see uploads.py).
"""
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, status
from sqlalchemy.orm import Session
from pathlib import Path

from app.database.connection import get_db, SessionLocal
from app.database.models import UploadedFile, Course, User
from app.upload.schemas import UploadedFileResponse
from app.upload.services import (
    extract_text_from_file,
    download_file_from_supabase,
    download_file_from_s3,
)
from app.auth.routes import get_current_teacher
from app.notifications.service import create_notification, notify_course_students
from app.notifications.types import NotificationType

router = APIRouter()


def _notify_clo_extraction_failed(db: Session, file_record: UploadedFile, reason: str) -> None:
    """Tells the uploading teacher that automatic CLO extraction from their outline did
    not work, instead of failing silently. Best-effort: a notification problem must never
    break the upload itself."""
    try:
        create_notification(
            db, file_record.teacher_id, NotificationType.FILE_PROCESSING_FAILED,
            title="Couldn't extract learning outcomes",
            message=(
                f"Automatic CLO extraction from '{file_record.filename}' failed ({reason[:120]}). "
                "Open the Concept Graph, go to Outcomes, and use auto-extract to retry."
            ),
            link=f"/course/{file_record.course_id}/graph",
        )
    except Exception as e:
        print(f"Warning: failed to send CLO extraction failure notice for file {file_record.id}: {e}")


def process_uploaded_file_task(file_id: int):
    """Background task: extract text (OCR'd automatically if scanned/an image - see
    upload/services.py), run the RAG ingestion pipeline (clean, chunk, caption
    images, dedup, embed, store as pgvector rows for semantic search), and stop
    there. It does NOT auto-trigger knowledge-graph concept extraction - that's the
    reviewed pipeline, started explicitly by a teacher via
    POST /api/content-processing/trigger/{course_id}, which goes through diff ->
    teacher review -> coordinator approval before anything reaches Neo4j. Auto-firing
    the old direct-write extraction here would let every upload silently bypass that
    review gate."""
    # Background tasks run outside a request, so they open (and later close) their own DB session.
    db: Session = SessionLocal()
    temp_filepath = None
    try:
        file_record = db.query(UploadedFile).filter(UploadedFile.id == file_id).first()
        if not file_record:
            return

        file_record.status = "Processing"
        db.commit()

        file_url = file_record.file_url
        is_s3 = file_url.startswith("s3://")
        is_supabase = file_url.startswith("supabase://")

        # Remote files are downloaded to a temp file so the extractors can read them from disk.
        if is_s3 or is_supabase:
            # Download to a temporary file. Kept around (not deleted immediately)
            # since the RAG pipeline's image extraction also needs to read the
            # original file.
            import tempfile
            with tempfile.NamedTemporaryFile(delete=False, suffix=f".{file_record.file_type}") as tmp:
                temp_filepath = Path(tmp.name)
                if is_s3:
                    tmp.write(download_file_from_s3(file_url))
                else:
                    tmp.write(download_file_from_supabase(file_url))
            filepath = temp_filepath
        else:
            filepath = Path(file_url)

        # Step 1: extract raw text (OCR for scanned PDFs/images) and mark the file Completed.
        extracted_text, used_ocr = extract_text_from_file(filepath, file_record.file_type)

        file_record.extracted_text = extracted_text
        file_record.used_ocr = used_ocr
        file_record.status = "Completed"
        db.commit()

        # If the teacher declared which outline chapters this file covers, locate where
        # each one starts now that the text exists. Best-effort: a failure leaves the
        # segments "pending" (visible in the coverage view) and never fails the upload.
        try:
            from app.curriculum.service import segment_file
            segment_file(db, file_record.id)
        except Exception as e:
            db.rollback()
            print(f"Warning: chapter segmentation failed for file ID {file_id}: {str(e)}")

        try:
            # Step 2: tell the teacher and students the file is ready (best-effort).
            course = db.query(Course).filter(Course.id == file_record.course_id).first()
            if course:
                create_notification(
                    db, course.teacher_id, NotificationType.FILE_PROCESSING_COMPLETED,
                    title="File processed successfully",
                    message=f"'{file_record.filename}' finished processing in {course.name}.",
                    link=f"/course/{course.id}",
                )
                notify_course_students(
                    db, course.id, NotificationType.NEW_COURSE_CONTENT,
                    title="New course content available",
                    message=f"New material '{file_record.filename}' was added to {course.name}.",
                    link=f"/course/{course.id}",
                )
        except Exception as e:
            print(f"Warning: failed to create file-processed notifications: {str(e)}")

        # RAG ingestion: clean -> chunk -> caption images -> dedup -> embed -> store.
        # Best-effort - a failure here doesn't roll back the successful text
        # extraction above (the file stays usable, just without semantic search
        # over it), so it's wrapped separately. rag_status is what actually records
        # the outcome now - `status` above only ever meant "text extraction done".
        try:
            # Step 3: RAG ingestion. Outlines are skipped (never embedded); normal materials are chunked and embedded.
            from app.rag.pipeline import process_file_for_rag
            course = db.query(Course).filter(Course.id == file_record.course_id).first()
            if file_record.material_kind == "outline":
                # process_file_for_rag also short-circuits on this, but skip the call
                # entirely so a genuine "outline, never embedded by design" is never
                # confused with a completed embed of zero chunks.
                file_record.rag_status = "Skipped"
                file_record.rag_error = None
                db.commit()

                # The outline text often already states CLOs/PLOs explicitly (a
                # "Course Learning Outcomes" section is standard in most syllabi) -
                # auto-extract them now instead of waiting for a teacher to click
                # the manual "auto-extract" action. Best-effort: no outline text,
                # no OPENROUTER_API_KEY, or a transient AI failure must not fail
                # this upload - see app/outcomes/services.py.
                try:
                    from app.outcomes.services import auto_extract_clos_for_course, auto_tag_untagged_concepts
                    extraction = auto_extract_clos_for_course(db, file_record.course_id, file_record.teacher_id)
                    if extraction.get("error"):
                        _notify_clo_extraction_failed(db, file_record, extraction["error"])
                    if extraction["created"]:
                        catalog_id = course.catalog_id if course and course.catalog_id is not None else file_record.course_id
                        # Covers the "outline uploaded after the graph already exists"
                        # ordering - if concepts are already in Neo4j, tag them with
                        # these brand-new CLOs right away rather than waiting for the
                        # next graph revision (the more common ordering's own hook,
                        # see revision_service.coordinator_decide).
                        auto_tag_untagged_concepts(db, catalog_id)
                except Exception as e:
                    print(f"Warning: CLO auto-extraction failed for file ID {file_id}: {str(e)}")
                    _notify_clo_extraction_failed(db, file_record, str(e))
            else:
                chunk_count = process_file_for_rag(
                    db=db,
                    course_id=file_record.course_id,
                    file_id=file_record.id,
                    course_name=course.name if course else "this course",
                    file_name=file_record.filename,
                    raw_text=extracted_text,
                    file_type=file_record.file_type,
                    filepath=filepath,
                    material_kind=file_record.material_kind,
                )
                file_record.rag_status = "Completed"
                file_record.rag_error = None
                db.commit()
                print(f"RAG pipeline stored {chunk_count} chunks for file ID {file_id}.")
        except Exception as e:
            db.rollback()
            file_record.rag_status = "Failed"
            file_record.rag_error = str(e)[:2000]
            db.commit()
            print(f"RAG pipeline error for file ID {file_id} (text extraction still succeeded): {str(e)}")

    except Exception as e:
        db.rollback()
        file_record = db.query(UploadedFile).filter(UploadedFile.id == file_id).first()
        if file_record:
            file_record.status = "Failed"
            db.commit()
            try:
                course = db.query(Course).filter(Course.id == file_record.course_id).first()
                if course:
                    # create_notification already emails the teacher in a background
                    # thread - no need for a second, duplicate send_notification_email call.
                    create_notification(
                        db, course.teacher_id, NotificationType.FILE_PROCESSING_FAILED,
                        title="File processing failed",
                        message=f"'{file_record.filename}' could not be processed in {course.name}. Please try re-uploading.",
                        link=f"/course/{course.id}",
                    )
            except Exception as notif_err:
                print(f"Warning: failed to create file-failed notification: {str(notif_err)}")
        print(f"Background parsing error for file ID {file_id}: {str(e)}")
    finally:
        if temp_filepath is not None and temp_filepath.exists():
            temp_filepath.unlink()
        db.close()


# POST /files/{id}/process - owner re-runs text extraction and RAG ingestion.
# UI→API: CourseDetail.tsx · handleReprocessFile() → uploadService.reprocessFile
@router.post("/{id}/process", response_model=UploadedFileResponse)
def reprocess_file(
    id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Manually re-trigger file parsing (text extraction + RAG ingestion)."""
    file_record = db.query(UploadedFile).filter(UploadedFile.id == id, UploadedFile.teacher_id == current_teacher.id).first()
    if not file_record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found or you are not the owner."
        )

    file_record.status = "Uploaded"
    file_record.rag_status = "Pending"
    file_record.rag_error = None
    db.commit()

    background_tasks.add_task(process_uploaded_file_task, file_record.id)
    return file_record
