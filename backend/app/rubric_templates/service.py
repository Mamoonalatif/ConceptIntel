"""Picking and applying a rubric template when an assignment or quiz is generated."""
import json
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.database.models import RubricTemplate
from app.rubric_templates.builtin import ASSIGNMENT_CRITERIA, QUIZ_CRITERIA, builtin_templates


def template_criteria(row: RubricTemplate) -> List[Dict[str, Any]]:
    try:
        data = json.loads(row.criteria_json or "[]")
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def resolve(db: Session, teacher_id: int, kind: str, template_id: Optional[int]) -> Optional[Dict[str, Any]]:
    """The template to use for an item of this kind ("assignment" or "quiz"): the one the teacher chose, else their default,
    else for a quiz the standard detailed rubric. For an assignment with nothing chosen it returns None, which keeps the
    AI-drafted rubric (already detailed) as before."""
    if template_id is not None:
        if template_id < 0:
            for b in builtin_templates():
                if b["id"] == template_id:
                    return b
        row = db.query(RubricTemplate).filter(RubricTemplate.id == template_id, RubricTemplate.teacher_id == teacher_id).first()
        if row:
            return {"id": row.id, "name": row.name, "criteria": template_criteria(row)}
    flag = RubricTemplate.default_for_assignment if kind == "assignment" else RubricTemplate.default_for_quiz
    row = db.query(RubricTemplate).filter(RubricTemplate.teacher_id == teacher_id, flag.is_(True)).first()
    if row:
        return {"id": row.id, "name": row.name, "criteria": template_criteria(row)}
    if kind == "quiz":
        return {"id": -2, "name": "Standard detailed rubric - quiz", "criteria": QUIZ_CRITERIA}
    return None


def _fill(text: Optional[str], concept: str) -> Optional[str]:
    return text.replace("{concept}", concept) if text else text


def _personalise(criteria: List[Dict[str, Any]], concept: str, clo_code: Optional[str]) -> List[Dict[str, Any]]:
    out = []
    for c in criteria:
        out.append({
            "title": c.get("title", ""), "description": _fill(c.get("description"), concept),
            "max_points": float(c.get("max_points") or 0), "clo_code": clo_code,
            "levels": [
                {"label": l.get("label", ""), "points": float(l.get("points") or 0), "description": _fill(l.get("description"), concept)}
                for l in c.get("levels", [])
            ],
        })
    return out


def apply(db: Session, teacher_id: int, content_type: str, template_id: Optional[int],
          result: Dict[str, Any], concept: str, clo_code: Optional[str]) -> Dict[str, Any]:
    """Adds the rubric to a freshly generated item. An assignment's criteria are replaced by the template's (its brief and
    tasks stay as written); a quiz gets the rubric stored beside its questions."""
    if content_type == "assignment":
        tpl = resolve(db, teacher_id, "assignment", template_id)
        if tpl and tpl["criteria"]:
            criteria = _personalise(tpl["criteria"], concept, clo_code)
            result["criteria"] = criteria
            result["points"] = sum(c["max_points"] for c in criteria) or result.get("points")
            result["rubric_template"] = tpl["name"]
    elif content_type in ("quiz", "mcq"):
        tpl = resolve(db, teacher_id, "quiz", template_id) if content_type == "quiz" else None
        if tpl and tpl["criteria"]:
            result["rubric"] = {"name": tpl["name"], "criteria": _personalise(tpl["criteria"], concept, clo_code)}
    return result
