"""Profile photo (avatar) upload, removal and serving.

Reuses the exact same storage dispatcher (S3 > Supabase > local disk) as course
content uploads - see app/upload/services.py. No second storage mechanism.

Endpoints (mounted under /api/auth):
- POST   /me/avatar            - upload/replace the current user's profile photo.
- DELETE /me/avatar            - remove the current user's profile photo.
- GET    /users/{user_id}/avatar - stream a user's profile photo bytes (authenticated).
"""
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.auth.routes.dependencies import get_current_user
from app.auth.schemas import UserResponse
from app.database.connection import get_db
from app.database.models import User
from app.upload.services import delete_stored_file, download_stored_file, get_content_type, store_file

router = APIRouter()

AVATAR_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
MAX_AVATAR_SIZE = 5 * 1024 * 1024  # 5 MB


# UI→API: ProfilePage.tsx · handlePhotoSelected() → authService.uploadAvatar
# UI→API: ProfilePhotoEditor.tsx · handlePhotoSelected() → authService.uploadAvatar
@router.post("/me/avatar", response_model=UserResponse)
def upload_avatar(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Upload/replace the current user's profile photo. Any previously stored photo
    is deleted first, so a user never accumulates orphaned files in storage."""
    extension = Path(file.filename).suffix.lower()
    if extension not in AVATAR_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported image type. Supported formats: {', '.join(sorted(AVATAR_EXTENSIONS))}"
        )

    content = file.file.read()
    if len(content) > MAX_AVATAR_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Image exceeds the {MAX_AVATAR_SIZE // (1024 * 1024)}MB size limit."
        )

    if current_user.avatar_url:
        try:
            delete_stored_file(current_user.avatar_url)
        except Exception as e:
            print(f"Warning: failed to delete previous avatar for user {current_user.id}: {str(e)}")

    try:
        # A fresh, unique filename per upload (not the original filename) so
        # re-uploading a photo with the same name (e.g. "photo.jpg" every
        # time) always produces a new avatar_url - both so any storage-layer
        # CDN caching keyed on the object path can't serve a stale copy, and
        # so the frontend has a value that reliably changes to cache-bust its
        # own avatar fetch against.
        unique_name = f"{uuid.uuid4().hex}{extension}"
        new_url = store_file(content, unique_name, extension, f"avatars/{current_user.id}")
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Avatar upload failed: {str(e)}")

    current_user.avatar_url = new_url
    db.commit()
    db.refresh(current_user)
    return current_user


# UI→API: ProfilePage.tsx · "Remove" button (handleRemovePhoto) → authService.deleteAvatar
@router.delete("/me/avatar", response_model=UserResponse)
def delete_avatar(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Remove the current user's profile photo (clears the field and deletes the
    stored file, whichever backend it lives in)."""
    if current_user.avatar_url:
        try:
            delete_stored_file(current_user.avatar_url)
        except Exception as e:
            print(f"Warning: failed to delete avatar file for user {current_user.id}: {str(e)}")
        current_user.avatar_url = None
        db.commit()
        db.refresh(current_user)
    return current_user


@router.get("/users/{user_id}/avatar")
def get_user_avatar(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Serve a user's profile photo bytes, regardless of storage backend - same
    authenticated-streaming approach as course file/material downloads (see
    app/upload/routes.py), since avatar_url is a private storage reference, not a
    public URL."""
    no_cache_headers = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}

    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.avatar_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No avatar for this user", headers=no_cache_headers)

    try:
        content = download_stored_file(user.avatar_url)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Failed to fetch avatar: {str(e)}", headers=no_cache_headers)

    extension = Path(user.avatar_url).suffix or ".jpg"
    # Never let the browser (or any intermediary) cache this response - a
    # replaced/removed photo must show up immediately, not after whatever
    # heuristic freshness lifetime the browser assigns to an unlabeled
    # response on this same URL.
    return Response(content=content, media_type=get_content_type(extension), headers=no_cache_headers)
