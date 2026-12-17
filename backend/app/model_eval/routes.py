"""Admin-only endpoints behind the "Model comparison" page."""
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from app.auth.routes import get_current_admin
from app.database.models import User
from app.model_eval import service

router = APIRouter(prefix="/model-eval", tags=["Model comparison"])


async def _read_text(upload: UploadFile) -> str:
    data = await upload.read(service.MAX_UPLOAD_BYTES + 1)
    if len(data) > service.MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "That file is too large (1 MB limit).")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The file is not UTF-8 text. Save the sheet as CSV (UTF-8).")


# UI→API: ModelComparisonPage.tsx · load() → modelEvalService.overview
@router.get("/overview")
def overview(_admin: User = Depends(get_current_admin)):
    """The model in use now, recent benchmark reports, and saved teacher-rating results."""
    return {"active": service.active_config(), "reports": service.list_reports(),
            "ratings": service.list_ratings()}


# UI→API: ModelComparisonPage.tsx · "Score ratings" button → modelEvalService.scoreRatings
@router.post("/ratings")
async def score_ratings(sheet: UploadFile = File(...), key: UploadFile = File(...),
                        _admin: User = Depends(get_current_admin)):
    """Accuracy per model from a teacher's filled-in blind sheet plus the key file the benchmark wrote."""
    sheet_text, key_text = await _read_text(sheet), await _read_text(key)
    try:
        result = service.score_ratings(sheet_text, key_text)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    result["name"] = service.save_ratings(result)
    return result
