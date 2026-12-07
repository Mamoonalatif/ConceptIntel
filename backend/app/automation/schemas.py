from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.automation.lecture_notes import LectureActivity


class AutomationSettingsOut(BaseModel):
    course_id: int
    auto_generate: bool
    content_types: List[str]
    days_ahead: int
    last_run_at: Optional[datetime] = None
    last_run_summary: Optional[Dict[str, Any]] = None


class AutomationSettingsUpdate(BaseModel):
    auto_generate: Optional[bool] = None
    content_types: Optional[List[str]] = None
    days_ahead: Optional[int] = None


class LectureNoteContent(BaseModel):
    key_points: List[str] = Field(min_length=1, max_length=20)
    clo_codes: List[str] = Field(default_factory=list)
    activity: LectureActivity
    questions: List[str] = Field(min_length=1, max_length=20)


class LectureNoteOut(BaseModel):
    id: int
    course_id: int
    topic_name: str
    week_label: Optional[str] = None
    title: str
    content: Dict[str, Any]
    status: str
    grounded_excerpts: int = 0
    generated_by_ai: bool = True
    reviewed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class LectureNoteEdit(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1)
    content: Optional[LectureNoteContent] = None


class LectureNoteReview(BaseModel):
    approve: bool
