"""File upload endpoints for course material (mounted at /files): upload, list, semantic search,
download, replace, delete, visibility and re-process. Uploaded files are parsed and fed to the RAG
pipeline by a background task.

The single `router` (prefix /files, tag "Content Upload") is assembled from sub-routers:
uploads (upload/delete/replace), visibility, listing (search/list/download), processing (re-process +
the background task)."""
from fastapi import APIRouter

from app.upload.routes._common import SUPPORTED_EXTENSIONS, MAX_FILE_SIZE, _store_file  # noqa: F401  (re-exported)
from app.upload.routes.processing import process_uploaded_file_task, _notify_clo_extraction_failed  # noqa: F401
from app.upload.routes.listing import _student_visible_file_ids  # noqa: F401
from app.upload.routes import uploads, visibility, listing, processing

router = APIRouter(prefix="/files", tags=["Content Upload"])
router.include_router(uploads.router)
router.include_router(visibility.router)
router.include_router(listing.router)
router.include_router(processing.router)
