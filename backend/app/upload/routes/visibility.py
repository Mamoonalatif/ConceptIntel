"""Student visibility of uploaded files (mounted under /files):
  PATCH /files/{id}/visibility - owner teacher shows or hides a course-material file for students
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import UploadedFile, User
from app.upload.schemas import UploadedFileResponse
from app.auth.routes import get_current_teacher

router = APIRouter()


# PATCH /files/{id}/visibility - owner teacher shows or hides a file for students.
# UI→API: ClassStream.tsx · "Posting" button (handlePostMeeting) → uploadService.setFileVisibility
# UI→API: CourseDetail.tsx · "Join link" button (handleCopyJoinLink) → uploadService.setFileVisibility
# UI→API: LectureFiles.tsx · "Shown to students" button (toggle) → uploadService.setFileVisibility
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
