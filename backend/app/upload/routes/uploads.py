"""Upload, delete and replace endpoints for course files (mounted under /files):
  POST   /files/upload/{course_id} - teacher uploads a file; validated, stored, recorded, processed in the background
  DELETE /files/{id}               - owner deletes the stored file and its metadata row
  PUT    /files/{id}               - owner swaps in a new file and re-queues processing
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, BackgroundTasks, status
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import UploadedFile, Course, User
from app.database.models import ContentChunk, FileChapterSegment, OutlineChapter, CourseSchedule
from app.upload.schemas import UploadedFileResponse
from app.upload.services import delete_stored_file
from app.auth.routes import get_current_teacher
from app.upload.routes._common import _store_file, _read_validated_upload
from app.upload.routes.processing import process_uploaded_file_task

router = APIRouter()


# POST /files/upload/{course_id} - teacher uploads a file; validated, stored, saved as a record, and
# processed in the background (see docstring for material_kind).
# UI→API: CourseDetail.tsx · handleFileUpload() → uploadService.uploadFile
# UI→API: CurriculumPanel.tsx · handleUpload() → uploadService.uploadFile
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
    file_path_obj, extension, content, file_size = _read_validated_upload(file)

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


# DELETE /files/{id} - owner deletes the stored file and its metadata row.
# UI→API: CourseDetail.tsx · handleDeleteFile() → uploadService.deleteFile
@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_file(
    id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Delete document and metadata."""
    # Kept fast on purpose: the database is remote, so the old version (ORM cascade = load every embedding chunk,
    # then delete them one by one, THEN wait on the storage API) took ~67s for 400 chunks. Now the dependent rows
    # go in a few set-based statements and the stored blob is removed after the response is sent.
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

    stored_ref = file_record.file_url
    # Rows that point at this file: chunks and chapter assignments belong to it (removed); outline chapters and
    # schedules only record it as their source (kept, source cleared). Without this a file that had been assigned
    # to a chapter failed on a foreign key.
    db.execute(delete(ContentChunk).where(ContentChunk.file_id == id))
    db.execute(delete(FileChapterSegment).where(FileChapterSegment.file_id == id))
    db.execute(update(OutlineChapter).where(OutlineChapter.source_file_id == id).values(source_file_id=None))
    db.execute(update(CourseSchedule).where(CourseSchedule.source_file_id == id).values(source_file_id=None))
    db.execute(delete(UploadedFile).where(UploadedFile.id == id))
    db.commit()
    # Best-effort and off the request path (delete_stored_file already swallows storage errors).
    background_tasks.add_task(delete_stored_file, stored_ref)
    return None


# PUT /files/{id} - owner swaps in a new file and re-queues processing.
# UI→API: CourseDetail.tsx · handleFileReplace() → uploadService.replaceFile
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

    file_path_obj, extension, content, file_size = _read_validated_upload(file)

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
