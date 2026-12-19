"""CRUD for a teacher's rubric templates (mounted at /api/rubric-templates)."""
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from app.auth.routes import get_current_teacher
from app.database.connection import get_db
from app.database.models import RubricTemplate, User
from app.rubric_templates.builtin import builtin_templates
from app.rubric_templates.service import template_criteria

router = APIRouter(prefix="/rubric-templates", tags=["Rubric templates"])


class LevelIn(BaseModel):
    label: str
    points: float
    description: Optional[str] = None


class CriterionIn(BaseModel):
    title: str
    description: Optional[str] = None
    max_points: float
    levels: List[LevelIn] = []

    @field_validator("max_points")
    @classmethod
    def positive(cls, v: float) -> float:
        if v < 0 or v > 1000:
            raise ValueError("max_points must be between 0 and 1000")
        return v


class TemplateIn(BaseModel):
    name: str
    applies_to: str = "both"
    criteria: List[CriterionIn]
    default_for_assignment: bool = False
    default_for_quiz: bool = False

    @field_validator("applies_to")
    @classmethod
    def kind(cls, v: str) -> str:
        if v not in ("assignment", "quiz", "both"):
            raise ValueError("applies_to must be assignment, quiz or both")
        return v

    @field_validator("name")
    @classmethod
    def named(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("a template needs a name")
        return v[:120]


def _out(row: RubricTemplate) -> Dict[str, Any]:
    return {
        "id": row.id, "name": row.name, "applies_to": row.applies_to, "criteria": template_criteria(row), "builtin": False,
        "default_for_assignment": bool(row.default_for_assignment), "default_for_quiz": bool(row.default_for_quiz),
    }


def _own(db: Session, user: User, template_id: int) -> RubricTemplate:
    row = db.query(RubricTemplate).filter(RubricTemplate.id == template_id, RubricTemplate.teacher_id == user.id).first()
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Rubric template not found.")
    return row


def _save(db: Session, user: User, row: RubricTemplate, body: TemplateIn) -> RubricTemplate:
    row.name, row.applies_to = body.name, body.applies_to
    row.criteria_json = json.dumps([c.model_dump() for c in body.criteria])
    # Only one default per kind: setting it here clears it on the teacher's other templates.
    if body.default_for_assignment:
        db.query(RubricTemplate).filter(RubricTemplate.teacher_id == user.id, RubricTemplate.id != (row.id or 0)).update({"default_for_assignment": False})
    if body.default_for_quiz:
        db.query(RubricTemplate).filter(RubricTemplate.teacher_id == user.id, RubricTemplate.id != (row.id or 0)).update({"default_for_quiz": False})
    row.default_for_assignment = body.default_for_assignment and body.applies_to in ("assignment", "both")
    row.default_for_quiz = body.default_for_quiz and body.applies_to in ("quiz", "both")
    return row


@router.get("")
def list_templates(db: Session = Depends(get_db), user: User = Depends(get_current_teacher)) -> List[Dict[str, Any]]:
    """The platform's standard rubrics first, then this teacher's own."""
    mine = db.query(RubricTemplate).filter(RubricTemplate.teacher_id == user.id).order_by(RubricTemplate.id).all()
    return builtin_templates() + [_out(r) for r in mine]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_template(body: TemplateIn, db: Session = Depends(get_db), user: User = Depends(get_current_teacher)):
    row = RubricTemplate(teacher_id=user.id)
    db.add(row)
    db.flush()
    _save(db, user, row, body)
    db.commit()
    db.refresh(row)
    return _out(row)


@router.put("/{template_id}")
def update_template(template_id: int, body: TemplateIn, db: Session = Depends(get_db), user: User = Depends(get_current_teacher)):
    row = _save(db, user, _own(db, user, template_id), body)
    db.commit()
    db.refresh(row)
    return _out(row)


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_template(template_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_teacher)):
    db.delete(_own(db, user, template_id))
    db.commit()
    return None
