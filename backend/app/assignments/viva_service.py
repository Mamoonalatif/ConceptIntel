"""Viva (oral check) support: questions the teacher can ask a student about THEIR OWN submission, plus the marks and
notes the teacher records afterwards. The questions come from one AI call made only when the teacher clicks the button;
the marks and notes are plain data the teacher types - nothing here changes the graded mark."""
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.content_processing.generation_service import _get_client, openrouter_payment_error_message, _reasoning_extra_body
from app.config import settings
from app.observability import trace_ai_call

logger = logging.getLogger("conceptintel.viva")

PROMPT = """You help a university teacher run a short oral check (viva) on ONE student's assignment submission.
Write exactly {n} questions the teacher can ask the student face to face. They must be answerable only by someone who
really wrote and understood the submission: ask why they chose an approach, ask them to explain or trace a specific part
of THEIR work, or to change it slightly ("what happens if ... instead?"). Quote or point to the student's own wording
or code where you can. No yes/no questions, no generic textbook questions.
For each give a one-sentence "listen_for": what a genuine answer would include.
Respond ONLY with JSON: {{"questions": [{{"question": "...", "listen_for": "..."}}]}}"""


def load(raw: Optional[str]) -> Dict[str, Any]:
    """The stored viva record (empty dict when there is none)."""
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


@trace_ai_call("assignment-viva-questions")
def generate_questions(assignment_title: str, assignment_text: str, submission_text: str, n: int = 4) -> List[Dict[str, str]]:
    """One AI call: n viva questions drawn from this student's own submission."""
    client = _get_client()
    try:
        response = client.chat.completions.create(
            model=settings.GENERATION_MODEL,
            messages=[
                {"role": "system", "content": PROMPT.format(n=n)},
                {"role": "user", "content": f"Assignment: {assignment_title}\n{assignment_text[:1500]}\n\nStudent submission:\n{submission_text[:7000]}"},
            ],
            response_format={"type": "json_object"},
            temperature=0.4,
            max_tokens=1500,
            timeout=90.0,
            extra_body=_reasoning_extra_body(),
        )
        data = json.loads(response.choices[0].message.content or "{}")
    except Exception as e:
        payment = openrouter_payment_error_message(e)
        if payment:
            raise RuntimeError(payment) from e
        raise
    out = []
    for q in data.get("questions") or []:
        if isinstance(q, dict) and q.get("question"):
            out.append({"question": str(q["question"]).strip(), "listen_for": str(q.get("listen_for") or "").strip()})
    if not out:
        raise ValueError("The model returned no viva questions.")
    return out[:n]


def merge(existing: Dict[str, Any], questions: Optional[list] = None, marks: Optional[float] = None,
          max_marks: Optional[float] = None, notes: Optional[str] = None, held: Optional[bool] = None,
          weight: Optional[float] = None) -> Dict[str, Any]:
    """Applies the teacher's edits to the stored record; only the fields that were sent change."""
    rec = dict(existing)
    if questions is not None:
        rec["questions"] = questions
    if marks is not None:
        rec["marks"] = marks
    if max_marks is not None:
        rec["max_marks"] = max_marks
    if notes is not None:
        rec["notes"] = notes
    if weight is not None:
        rec["weight"] = max(0.0, min(100.0, weight))
    if held is not None:
        rec["held"] = held
        rec["held_at"] = datetime.utcnow().isoformat() if held else None
    return rec


def apply_to_grade(sub: Any) -> None:
    """Blends the viva into the submission's grade. The written grade is remembered (`written_grade`) so the blend can be
    undone or redone: final = written x (1 - w) + viva% x w, where w is the teacher's chosen weight. Counted only once the
    viva is held, has marks and a weight above 0; otherwise the grade is the written grade."""
    if sub.grade is None or not sub.viva_json:
        return
    rec = load(sub.viva_json)
    if "written_grade" not in rec:
        rec["written_grade"] = sub.grade
    w = float(rec.get("weight") or 0) / 100.0
    marks, top = rec.get("marks"), rec.get("max_marks")
    counted = bool(rec.get("held")) and marks is not None and top and w > 0
    written = float(rec["written_grade"])
    sub.grade = round(written * (1 - w) + (float(marks) / float(top) * 100.0) * w, 2) if counted else written
    rec["counted"] = counted
    sub.viva_json = json.dumps(rec)


def reset_written_grade(sub: Any) -> None:
    """Call when a new written grade is set (approve / override): the viva is blended into it afresh."""
    if sub.viva_json:
        rec = load(sub.viva_json)
        rec["written_grade"] = sub.grade
        sub.viva_json = json.dumps(rec)
        apply_to_grade(sub)
