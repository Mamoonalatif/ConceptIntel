# File upload endpoints for course material: upload, list, semantic search, download, replace, delete
# and re-process. Uploaded files are parsed and fed to the RAG pipeline by a background task.
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, BackgroundTasks, status
from fastapi.responses import FileResponse
from fastapi import Response
from sqlalchemy.orm import Session
from typing import List, Optional
from pathlib import Path

from app.database.connection import get_db, SessionLocal
from app.database.models import UploadedFile, Course, User
from app.upload.schemas import UploadedFileResponse
from app.upload.services import (
    extract_text_from_file,
    download_file_from_supabase,
    download_file_from_s3,
    store_file,
    delete_stored_file,
    get_content_type
)
from app.rag.validation import validate_file_content
from app.courses.access import assert_course_access
from app.auth.routes import get_current_teacher, get_current_user
from app.notifications.service import create_notification, notify_course_students
from app.notifications.types import NotificationType


router = APIRouter(prefix="/files", tags=["Content Upload"])

# Allowed upload file types (checked by extension, then verified by content sniffing).
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".pptx", ".ppt", ".txt", ".jpg", ".jpeg", ".png"}
MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB


def _store_file(content: bytes, filename: str, extension: str, course_id: int) -> str:
    """Thin HTTPException-wrapping shim over the shared store_file dispatcher (S3 >
    Supabase > local disk) - see app/upload/services.py."""
    try:
        return store_file(content, filename, extension, f"course_{course_id}")
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"File upload failed: {str(e)}")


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


# POST /files/upload/{course_id} - teacher uploads a file; validated, stored, saved as a record, and
# processed in the background (see docstring for material_kind).
@router.post("/upload/{course_id}", response_model=UploadedFileResponse, status_code=status.HTTP_201_CREATED)
def upload_file(
    course_id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    material_kind: str = Form("material"),
    # Comma-separated outline chapter ids this file covers (e.g. "12,13"), for course
    # material uploaded against an approved outline. chapters_complete is the teacher's
    # confirmation that the file holds the WHOLE of each listed chapter.
    chapter_ids: Optional[str] = Form(None),
    chapters_complete: bool = Form(True),
    visible_to_students: bool = Form(False),
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Upload one course file.

    material_kind splits the two genuinely different things a teacher uploads:

      "material" - slides, notes, textbook chapters. Chunked and embedded, then
                   retrieved to ground content generation and assignment grading.
      "outline"  - the course outline / syllabus. Never embedded (see
                   app/rag/pipeline.py for why), and fed to concept extraction as
                   structured scope context instead.

    The distinction is not cosmetic. Before it existed, an uploaded outline was
    mined for concepts like "Credit Hours", "Code PHY", "TEXT AND MATERIAL" and
    "Halliday" (a textbook author's surname), all of which landed in the concept
    graph as if they were course concepts.
    """
    # 1. Validate course exists and teacher owns it
    course = db.query(Course).filter(Course.id == course_id, Course.teacher_id == current_teacher.id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found or you are not the instructor."
        )

    # 2. Validate file extension
    file_path_obj = Path(file.filename)
    extension = file_path_obj.suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type. Supported formats: {', '.join(SUPPORTED_EXTENSIONS)}"
        )

    # Read content to check size and upload
    try:
        content = file.file.read()
        file_size = len(content)
        if file_size > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File exceeds maximum size limit of {MAX_FILE_SIZE / 1024 / 1024}MB."
            )
    except Exception as e:
        if isinstance(e, HTTPException):
            raise e
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to read file contents: {str(e)}"
        )

    # Verify the file's actual content matches its claimed extension (magic-byte
    # sniffing) - a renamed/spoofed file is rejected here even though the extension
    # check above passed.
    try:
        validate_file_content(content, extension)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    safe_filename = file_path_obj.name
    file_type = extension.replace(".", "")

    kind = (material_kind or "material").strip().lower()
    if kind not in ("material", "outline"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="material_kind must be either 'material' or 'outline'.",
        )

    # Chapter declaration is validated BEFORE the file is stored, so a bad chapter id
    # or an unapproved outline rejects the upload instead of leaving an orphan file.
    declared_chapter_ids: List[int] = []
    if chapter_ids and chapter_ids.strip():
        if kind != "material":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail="Only course material can be assigned to chapters.")
        try:
            parsed = [int(x) for x in chapter_ids.split(",") if x.strip()]
        except ValueError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail="chapter_ids must be comma-separated numbers.")
        if course.catalog_id is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail="This course is not linked to a catalog course, so it has no outline chapters.")
        from app.curriculum.service import check_chapter_ids
        declared_chapter_ids = check_chapter_ids(db, course.catalog_id, parsed)

    # 3. Store file (S3 > Supabase > local, whichever is configured)
    file_url = _store_file(content, safe_filename, extension, course_id)

    # 4. Create metadata record
    new_file = UploadedFile(
        course_id=course_id,
        teacher_id=current_teacher.id,
        filename=safe_filename,
        file_url=file_url,
        file_type=file_type,
        file_size=file_size,
        material_kind=kind,
        visible_to_students=bool(visible_to_students) and kind == "material",
        status="Uploaded"
    )
    db.add(new_file)
    db.commit()
    db.refresh(new_file)

    if declared_chapter_ids:
        from app.curriculum.service import declare_file_chapters
        declare_file_chapters(db, new_file, course.catalog_id, declared_chapter_ids, chapters_complete)

    # 5. Queue text parsing in background task
    background_tasks.add_task(process_uploaded_file_task, new_file.id)

    return new_file


# Ids of this course's files the teacher has chosen to share with students.
def _student_visible_file_ids(db: Session, course_id: int) -> set:
    rows = db.query(UploadedFile.id).filter(
        UploadedFile.course_id == course_id, UploadedFile.visible_to_students.is_(True)).all()
    return {r[0] for r in rows}


# PATCH /files/{id}/visibility - owner teacher shows or hides a file for students.
@router.patch("/{id}/visibility", response_model=UploadedFileResponse)
def set_file_visibility(
    id: int,
    body: dict,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    f = db.query(UploadedFile).filter(UploadedFile.id == id, UploadedFile.teacher_id == current_teacher.id).first()
    if not f:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    if f.material_kind != "material":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only course material can be shared with students.")
    f.visible_to_students = bool(body.get("visible_to_students"))
    db.commit()
    db.refresh(f)
    return f


# GET /files/course/{id}/search - semantic (vector) search over the course's chunks.
@router.get("/course/{course_id}/search")
def search_course_content(
    course_id: int,
    q: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Semantic search over a course's uploaded material (text chunks + image
    captions). Returns only matches above the similarity threshold - an empty list
    means nothing relevant was found, which callers should surface as-is rather than
    forcing a low-confidence result into an AI prompt (see app/rag/retrieval.py)."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    assert_course_access(db, course, current_user)

    from app.rag.retrieval import retrieve
    results = retrieve(db, course_id, q)
    if current_user.role == "student":
        shown = _student_visible_file_ids(db, course_id)
        results = [r for r in results if r.get("file_id") in shown]
    return results


# GET /files/course/{id} - metadata for every file in a course.
@router.get("/course/{course_id}", response_model=List[UploadedFileResponse])
def list_course_files(
    course_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Retrieve metadata of all uploaded files for a course."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found"
        )
    assert_course_access(db, course, current_user)
    q = db.query(UploadedFile).filter(UploadedFile.course_id == course_id)
    if current_user.role == "student":
        q = q.filter(UploadedFile.visible_to_students.is_(True))
    return q.all()


# GET /files/{id} - streams a file from S3, Supabase or local disk after an access check.
@router.get("/{id}")
def download_file(
    id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Download/view the file by ID, regardless of which storage backend it lives in."""
    file_record = db.query(UploadedFile).filter(UploadedFile.id == id).first()
    if not file_record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found"
        )
    course = db.query(Course).filter(Course.id == file_record.course_id).first()
    if course:
        assert_course_access(db, course, current_user)
    if current_user.role == "student" and not file_record.visible_to_students:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

    file_url = file_record.file_url

    if file_url.startswith("s3://"):
        # Bucket is private - stream the bytes through our own API rather than a
        # public URL, so access stays gated behind our auth.
        try:
            content = download_file_from_s3(file_url)
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Failed to fetch file from S3: {str(e)}")
        return Response(
            content=content,
            media_type=get_content_type(f".{file_record.file_type}"),
            headers={"Content-Disposition": f'attachment; filename="{file_record.filename}"'},
        )

    if file_url.startswith("supabase://"):
        # Bucket is private - same authenticated-streaming approach as S3.
        try:
            content = download_file_from_supabase(file_url)
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Failed to fetch file from Supabase: {str(e)}")
        return Response(
            content=content,
            media_type=get_content_type(f".{file_record.file_type}"),
            headers={"Content-Disposition": f'attachment; filename="{file_record.filename}"'},
        )

    filepath = Path(file_url)
    if not filepath.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Physical file does not exist on disk."
        )

    return FileResponse(
        path=filepath,
        filename=file_record.filename,
        media_type="application/octet-stream"
    )


# DELETE /files/{id} - owner deletes the stored file and its metadata row.
@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_file(
    id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Delete document and metadata."""
    file_record = db.query(UploadedFile).filter(UploadedFile.id == id).first()
    if not file_record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File metadata not found"
        )

    if file_record.teacher_id != current_teacher.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to delete this file."
        )

    delete_stored_file(file_record.file_url)

    db.delete(file_record)
    db.commit()
    return None


# PUT /files/{id} - owner swaps in a new file and re-queues processing.
@router.put("/{id}", response_model=UploadedFileResponse)
def replace_file(
    id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Replace an existing file with a new file."""
    file_record = db.query(UploadedFile).filter(UploadedFile.id == id).first()
    if not file_record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found"
        )

    if file_record.teacher_id != current_teacher.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to modify this file."
        )

    file_path_obj = Path(file.filename)
    extension = file_path_obj.suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type. Supported formats: {', '.join(SUPPORTED_EXTENSIONS)}"
        )

    try:
        content = file.file.read()
        file_size = len(content)
        if file_size > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File exceeds maximum size limit of {MAX_FILE_SIZE / 1024 / 1024}MB."
            )
    except Exception as e:
        if isinstance(e, HTTPException):
            raise e
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to read file contents: {str(e)}"
        )

    # Verify the file's actual content matches its claimed extension (magic-byte
    # sniffing) - a renamed/spoofed file is rejected here even though the extension
    # check above passed.
    try:
        validate_file_content(content, extension)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    # 3. Delete old file from storage
    delete_stored_file(file_record.file_url)

    # 4. Save new file to storage (S3 > Supabase > local, whichever is configured)
    safe_filename = file_path_obj.name
    file_type = extension.replace(".", "")
    new_url = _store_file(content, safe_filename, extension, file_record.course_id)

    # 5. Update metadata record
    file_record.filename = safe_filename
    file_record.file_url = new_url
    file_record.file_type = file_type
    file_record.file_size = file_size
    file_record.status = "Uploaded"
    file_record.extracted_text = None
    file_record.used_ocr = False
    file_record.rag_status = "Pending"
    file_record.rag_error = None

    db.commit()
    db.refresh(file_record)

    background_tasks.add_task(process_uploaded_file_task, file_record.id)

    return file_record


# POST /files/{id}/process - owner re-runs text extraction and RAG ingestion.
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
