# Course materials endpoints: teachers post/edit/delete reference resources (files or links);
# enrolled students and staff list and download them.
import threading
from datetime import datetime
from pathlib import Path
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404
from app.database.connection import get_db, SessionLocal
from app.database.models import Material, Course, User
from app.materials.schemas import MaterialResponse, MaterialUpdate
from app.auth.routes import get_current_user, get_current_teacher
from app.courses.access import assert_course_access
from app.upload.services import store_file, download_stored_file, delete_stored_file, get_content_type
from app.notifications.service import notify_course_students
from app.notifications.types import NotificationType
from app.notifications.ai_summary import generate_posting_summary

router = APIRouter(prefix="/courses", tags=["Materials"])

# Materials are reference resources, not submittable coursework, so the accepted
# formats lean toward slides/readings/media rather than assignment deliverables -
# mirrors assignments/routes.py's SUPPORTED_EXTENSIONS pattern.
# File types a teacher may attach to a material.
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".txt", ".zip", ".jpg", ".jpeg", ".png", ".mp4", ".mp3"}
MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB


# Fetches a course by ID or raises 404.
def _notify_material_posted_background(course_id: int, material_id: int) -> None:
    """Runs off the request thread - see the call site in create_material for
    why. Split into two short-lived DB sessions around the LLM call rather
    than one held open across it - see the equivalent function in
    app/assignments/routes.py for why that matters for the whole app's
    connection pool, not just this one endpoint."""
    bg_db = SessionLocal()
    try:
        course = bg_db.query(Course).filter(Course.id == course_id).first()
        material = bg_db.query(Material).filter(Material.id == material_id).first()
        if not course or not material:
            return
        content = f"Posted in {course.name}. {material.description or ''}".strip()
        title = material.title
    finally:
        bg_db.close()

    try:
        summary = generate_posting_summary("material", title, content)
        bg_db = SessionLocal()
        try:
            notify_course_students(
                bg_db, course_id, NotificationType.MATERIAL_POSTED,
                title=f"New material: {title}",
                message=summary,
                link=f"/course/{course_id}",
            )
        finally:
            bg_db.close()
    except Exception as e:
        print(f"Warning: failed to create material notifications: {str(e)}")
    finally:
        bg_db.close()


# Reads the uploaded file into memory after checking its extension and the 25MB size limit.
def _read_and_validate_upload(file: UploadFile) -> tuple[bytes, str, str]:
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


# Converts a Material ORM row into the API response model (adds teacher name).
def _to_response(m: Material) -> MaterialResponse:
    return MaterialResponse(
        id=m.id,
        course_id=m.course_id,
        teacher_id=m.teacher_id,
        teacher_name=m.teacher.full_name if m.teacher else None,
        title=m.title,
        description=m.description,
        attachment_filename=m.attachment_filename,
        external_link=m.external_link,
        created_at=m.created_at,
        updated_at=m.updated_at,
    )


# GET /courses/{id}/materials - newest-first list, visible to users with course access.
@router.get("/{course_id}/materials", response_model=List[MaterialResponse])
def list_materials(
    course_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Newest-first list of a course's posted materials - same visibility rule as
    the rest of the class stream content (see assert_course_access)."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)

    materials = (
        db.query(Material)
        .filter(Material.course_id == course_id)
        .order_by(Material.created_at.desc())
        .all()
    )
    return [_to_response(m) for m in materials]


# POST /courses/{id}/materials - the course teacher posts a material (optional file/link), then
# students are notified in a background thread so the request returns quickly.
# UI→API: ClassStream.tsx · "Posting" button (handlePostMaterial) → materialService.create
@router.post("/{course_id}/materials", response_model=MaterialResponse, status_code=status.HTTP_201_CREATED)
def create_material(
    course_id: int,
    title: str = Form(...),
    description: Optional[str] = Form(None),
    external_link: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    course = _get_course_or_404(db, course_id)
    if course.teacher_id != current_teacher.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not the instructor of this course.")

    attachment_url = None
    attachment_filename = None
    if file is not None and file.filename:
        content, extension, safe_filename = _read_and_validate_upload(file)
        attachment_url = store_file(content, safe_filename, extension, f"materials/{course_id}")
        attachment_filename = safe_filename

    material = Material(
        course_id=course_id, teacher_id=current_teacher.id, title=title, description=description,
        attachment_url=attachment_url, attachment_filename=attachment_filename, external_link=external_link,
    )
    db.add(material)
    db.commit()
    db.refresh(material)

    # Backgrounded - see _notify_material_posted_background docstring.
    threading.Thread(target=_notify_material_posted_background, args=(course_id, material.id), daemon=True).start()

    return _to_response(material)


# Loads a material in this course and checks the caller posted it (404/403 otherwise).
def _get_owned_material(db: Session, course_id: int, material_id: int, teacher_id: int) -> Material:
    material = (
        db.query(Material)
        .filter(Material.id == material_id, Material.course_id == course_id)
        .first()
    )
    if not material:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Material not found")
    if material.teacher_id != teacher_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only manage your own materials.")
    return material


# PATCH .../materials/{id} - owner edits title, description or link.
@router.patch("/{course_id}/materials/{material_id}", response_model=MaterialResponse)
def update_material(
    course_id: int,
    material_id: int,
    payload: MaterialUpdate,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    material = _get_owned_material(db, course_id, material_id, current_teacher.id)
    if payload.title is not None:
        material.title = payload.title
    if payload.description is not None:
        material.description = payload.description
    if payload.external_link is not None:
        material.external_link = payload.external_link
    material.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(material)
    return _to_response(material)


# DELETE .../materials/{id} - owner deletes it; the stored file is removed best-effort.
# UI→API: ClassStream.tsx · "Delete" button (handleDeleteMaterial) → materialService.remove
@router.delete("/{course_id}/materials/{material_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_material(
    course_id: int,
    material_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    material = _get_owned_material(db, course_id, material_id, current_teacher.id)
    if material.attachment_url:
        try:
            delete_stored_file(material.attachment_url)
        except Exception as e:
            print(f"Warning: failed to delete material attachment: {str(e)}")
    db.delete(material)
    db.commit()
    return None


# GET .../materials/{id}/download - streams the attachment to users with course access.
# UI→API: ClassStream.tsx · "Posting" button (handlePostMeeting) → materialService.downloadAttachmentUrl
@router.get("/{course_id}/materials/{material_id}/download")
def download_material_attachment(
    course_id: int,
    material_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)
    material = db.query(Material).filter(Material.id == material_id, Material.course_id == course_id).first()
    if not material or not material.attachment_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No attachment for this material")

    content = download_stored_file(material.attachment_url)
    content_type = get_content_type(Path(material.attachment_filename).suffix)
    return Response(
        content=content, media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{material.attachment_filename}"'},
    )
