"""Turns an uploaded course outline into the Chapter -> Topic skeleton.

The model proposes the structure; `sanitize_structure` guarantees the invariants the
rest of the system relies on (sequential numbering, clean single-line names, no exam /
admin rows, no duplicate topics) no matter what the model returns. The result is a
DRAFT that a teacher reviews and edits before any content is uploaded against it.
"""
import logging
import re
from typing import Any, Dict, List

from app.content_processing.generation_service import _dedup_key, normalize_concept_name
from app.curriculum.llm import call_json
from app.observability import trace_ai_call

logger = logging.getLogger("conceptintel.curriculum.outline")

MAX_CHAPTERS = 40
MAX_TOPICS_PER_CHAPTER = 25
MAX_OUTLINE_CHARS = 14000

# Weeks/rows of an outline that are assessments, not teaching content.
_NOT_TEACHING = re.compile(
    r"\b(mid[\s-]?terms?|final|exam(ination)?s?|revision|quiz(zes)?|viva|assessment|presentation[s]?)\b", re.I
)

OUTLINE_PROMPT = """You are reading a university course outline and extracting its CONTENT STRUCTURE:
the chapters (or units) the course is taught in, and the topics listed under each.

Rules:
1. Use the outline's own structure and wording. Prefer explicit chapters/units. If the
   outline only has a week-by-week plan, use the textbook chapter references in its
   Reading column to group weeks into chapters; if there are none, group consecutive
   weeks that share a theme into one chapter and title it by that theme.
2. A topic is a short heading phrase taken from the outline (e.g. "Binary Addition"),
   not a sentence, and not a full learning concept. Keep the outline's order.
3. NEVER include administrative or assessment rows: course information, credit hours,
   CLO/PLO tables, grading, attendance, textbook lists, mid-term / final exams,
   quizzes, revision weeks. If a week is "Revision + Boolean Algebra", keep only
   "Boolean Algebra".
4. Do not invent chapters or topics that the outline does not support. An outline with
   no teaching content returns {"chapters": []}.

Respond ONLY with valid JSON:
{"chapters": [{"number": 1, "title": "Chapter title", "topics": ["Topic one", "Topic two"]}]}"""


def sanitize_structure(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Cleans the model's chapter list: renumbers 1..n in order, normalises names,
    drops assessment/admin rows and duplicate topics, and caps sizes."""
    chapters = data.get("chapters") if isinstance(data, dict) else None
    if not isinstance(chapters, list):
        return []
    out: List[Dict[str, Any]] = []
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        title = normalize_concept_name(ch.get("title", ""))
        if not title or _NOT_TEACHING.search(title):
            continue
        topics: List[str] = []
        seen = set()
        for t in ch.get("topics") or []:
            name = normalize_concept_name(t if isinstance(t, str) else "")
            key = _dedup_key(name)
            if len(name) < 2 or not key or key in seen or _NOT_TEACHING.search(name):
                continue
            seen.add(key)
            topics.append(name)
        out.append({"title": title, "topics": topics[:MAX_TOPICS_PER_CHAPTER]})
        if len(out) >= MAX_CHAPTERS:
            break
    # A chapter listed twice (same title) is one chapter: merge its topics.
    merged: List[Dict[str, Any]] = []
    index: Dict[str, Dict[str, Any]] = {}
    for ch in out:
        key = _dedup_key(ch["title"])
        if key in index:
            have = {_dedup_key(t) for t in index[key]["topics"]}
            index[key]["topics"] += [t for t in ch["topics"] if _dedup_key(t) not in have]
        else:
            index[key] = ch
            merged.append(ch)
    return [{"number": i + 1, "title": c["title"], "topics": c["topics"]} for i, c in enumerate(merged)]


@trace_ai_call("outline-structure")
def parse_outline_structure(outline_text: str) -> List[Dict[str, Any]]:
    """LLM-extracts and sanitizes the chapter/topic structure of an outline's text."""
    if not (outline_text or "").strip():
        return []
    data = call_json(OUTLINE_PROMPT, f"Course outline:\n\n{outline_text[:MAX_OUTLINE_CHARS]}", max_tokens=4000)
    return sanitize_structure(data)
