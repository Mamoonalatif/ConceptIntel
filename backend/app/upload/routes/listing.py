"""Read endpoints for a course's files (mounted under /files):
  GET /files/course/{course_id}/search - semantic (vector) search over the course's chunks
  GET /files/course/{course_id}        - metadata for every file in a course
  GET /files/{id}                      - streams a file from S3, Supabase or local disk after an access check
"""
from pathlib import Path
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, defer

from app.database.connection import get_db
from app.database.models import UploadedFile, Course, User
from app.upload.schemas import UploadedFileResponse
from app.upload.services import download_file_from_supabase, download_file_from_s3, get_content_type
from app.courses.access import assert_course_access
from app.auth.routes import get_current_user

router = APIRouter()


def _attachment_response(content: bytes, file_record: UploadedFile) -> Response:
    """Streams remote-storage bytes back as a download, with the stored filename and a content type
    derived from the file's extension."""
    return Response(
        content=content,
        media_type=get_content_type(f".{file_record.file_type}"),
        headers={"Content-Disposition": f'attachment; filename="{file_record.filename}"'},
    )


# Ids of this course's files the teacher has chosen to share with students.
def _student_visible_file_ids(db: Session, course_id: int) -> set:
    rows = db.query(UploadedFile.id).filter(
        UploadedFile.course_id == course_id, UploadedFile.visible_to_students.is_(True)).all()
    return {r[0] for r in rows}


# GET /files/course/{id}/search - semantic (vector) search over the course's chunks.
# UI→API: CourseDetail.tsx · "SearchQuery" button (handleSearch) → uploadService.searchContent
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
# UI→API: CourseDetail.tsx · "Try Again" button (fetchData) → uploadService.getCourseFiles
# UI→API: LectureFiles.tsx · load() → uploadService.getCourseFiles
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
    # The response is metadata only. extracted_text is the WHOLE document (a book is megabytes) and was being
    # pulled from the remote database for every file on every poll just to be thrown away.
    q = db.query(UploadedFile).options(defer(UploadedFile.extracted_text)).filter(UploadedFile.course_id == course_id)
    if current_user.role == "student":
        q = q.filter(UploadedFile.visible_to_students.is_(True))
    return q.all()


# GET /files/{id}/link - a short-lived direct link to the file, so opening it does not go through this server.
# Same access rules as the download. `url` is null when the file is not in Supabase; the client then falls back to GET /files/{id}.
@router.get("/{id}/link")
def file_link(id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    file_record = db.query(UploadedFile).filter(UploadedFile.id == id).first()
    if not file_record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    course = db.query(Course).filter(Course.id == file_record.course_id).first()
    if course:
        assert_course_access(db, course, current_user)
    if current_user.role == "student" and not file_record.visible_to_students:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    if not (file_record.file_url or "").startswith("supabase://"):
        return {"url": None}
    try:
        return {"url": signed_supabase_url(file_record.file_url)}
    except Exception:
        return {"url": None}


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
        return _attachment_response(content, file_record)

    if file_url.startswith("supabase://"):
        # Bucket is private - same authenticated-streaming approach as S3.
        try:
            content = download_file_from_supabase(file_url)
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Failed to fetch file from Supabase: {str(e)}")
        return _attachment_response(content, file_record)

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
