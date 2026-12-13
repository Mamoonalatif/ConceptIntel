"""Helpers shared by the upload route modules: allowed types / size limit, the storage shim that
turns failures into HTTP 500, and the validation both upload and replace run on an incoming file."""
from pathlib import Path
from typing import Tuple

from fastapi import HTTPException, UploadFile, status

from app.upload.services import store_file
from app.rag.validation import validate_file_content

# Allowed upload file types (checked by extension, then verified by content sniffing).
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".pptx", ".ppt", ".txt", ".md", ".html", ".htm", ".csv", ".xlsx",
                        ".jpg", ".jpeg", ".png"}
MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB


def _store_file(content: bytes, filename: str, extension: str, course_id: int) -> str:
    """Thin HTTPException-wrapping shim over the shared store_file dispatcher (S3 >
    Supabase > local disk) - see app/upload/services.py."""
    try:
        return store_file(content, filename, extension, f"course_{course_id}")
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"File upload failed: {str(e)}")


def _read_validated_upload(file: UploadFile) -> Tuple[Path, str, bytes, int]:
    """Validates an incoming upload (extension allowed, size within MAX_FILE_SIZE, content matches
    the claimed extension) and returns (path object of the filename, lowercase extension, content, size)."""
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
    return file_path_obj, extension, content, file_size
