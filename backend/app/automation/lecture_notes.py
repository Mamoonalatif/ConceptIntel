"""Lecture-notes generation for one schedule topic (teacher-automation pipeline).

Mirrors content_generation.service: grounded in retrieved course excerpts, the model's
JSON is validated against a strict schema and retried up to 3 times, and a payment /
credit error aborts immediately instead of burning retries.
"""
import json
import logging
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.config import settings
from app.content_generation.service import _client_or_raise
from app.content_processing.generation_service import _reasoning_extra_body, openrouter_payment_error_message

logger = logging.getLogger("conceptintel.automation.lecture_notes")


class LectureActivity(BaseModel):
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    duration_minutes: int = Field(default=10, ge=1, le=120)


class LectureNoteOut(BaseModel):
    key_points: List[str] = Field(min_length=3, max_length=12)
    clo_codes: List[str] = Field(default_factory=list)
    activity: LectureActivity
    questions: List[str] = Field(min_length=5, max_length=8)

    @field_validator("key_points", "questions")
    @classmethod
    def _non_blank(cls, v: List[str]) -> List[str]:
        v = [x.strip() for x in v if isinstance(x, str) and x.strip()]
        if not v:
            raise ValueError("list must not be empty")
        return v


def _system_prompt(has_context: bool) -> str:
    grounding = (
        "Ground every point in the COURSE MATERIAL EXCERPTS provided; use the course's own terminology and notation "
        "and do not introduce topics the material never covers."
        if has_context else
        "No course material was found for this topic, so keep the notes general and conservative."
    )
    return (
        "You are an experienced university instructor preparing lecture notes for ONE class session. "
        f"{grounding} Respond with a single JSON object with exactly these keys: "
        '"key_points" (4-8 short strings, the points to teach), '
        '"clo_codes" (the codes, taken ONLY from the provided CLO list, that this topic supports; may be empty), '
        '"activity" ({"title", "description", "duration_minutes"} - one concrete suggested in-class activity), '
        '"questions" (between 5 and 8 questions the instructor can ask students to check understanding, '
        "ordered from recall to application). No markdown, no extra keys."
    )


def generate_lecture_notes(
    topic: str, course_name: str, clos: List[Dict[str, str]], rag_context: str = "", course_outline: str = "",
) -> Dict[str, Any]:
    """Returns a validated notes payload (see LectureNoteOut) for `topic`. Raises RuntimeError on failure."""
    clo_text = "\n".join(f"- {c['code']}: {c['title']}" for c in clos) or "(no CLOs defined for this course)"
    parts = [f"Course: {course_name}", f"Topic for this session: {topic}", f"Course learning outcomes (CLOs):\n{clo_text}"]
    if course_outline:
        parts.append(f"Course outline (for scope only):\n{course_outline[:2500]}")
    if rag_context:
        parts.append(f"COURSE MATERIAL EXCERPTS:\n{rag_context}")
    user_content = "\n\n".join(parts)

    client = _client_or_raise()
    valid_codes = {c["code"] for c in clos}
    last_error: Optional[Exception] = None
    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=settings.GENERATION_MODEL,
                messages=[
                    {"role": "system", "content": _system_prompt(bool(rag_context))},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
                temperature=0.4,
                max_tokens=3000,
                timeout=60.0,
                extra_body=_reasoning_extra_body(),
            )
            raw = response.choices[0].message.content
            if not raw:
                raise ValueError(f"Model returned empty content (finish_reason={response.choices[0].finish_reason}).")
            data = LectureNoteOut.model_validate(json.loads(raw)).model_dump()
            # The model may invent codes; only keep ones that really exist for this course.
            data["clo_codes"] = [c for c in data["clo_codes"] if c in valid_codes]
            return data
        except (json.JSONDecodeError, ValidationError, ValueError) as e:
            last_error = e
            logger.warning("Lecture notes attempt %d/3 failed validation: %s", attempt + 1, e)
        except Exception as e:  # noqa: BLE001
            payment_message = openrouter_payment_error_message(e)
            if payment_message:
                raise RuntimeError(payment_message) from e
            last_error = e
            logger.warning("Lecture notes attempt %d/3 failed: %s: %s", attempt + 1, type(e).__name__, e)
    raise RuntimeError(f"Lecture notes generation failed after 3 attempts: {last_error}")
