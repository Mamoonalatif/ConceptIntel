"""Decides what a question generator may read for a concept when it is scoped to chapters.

A concept has a general description plus one ChapterContext per chapter that touches
it (knowledge_graph/services.get_concept_material_by_chapter). Scope rules:

  * chapter_numbers given -> ONLY those chapters' contexts are used as grounding, and
    the concept must actually be covered by at least one of them. Course-wide
    retrieval is skipped by the caller, because RAG chunks carry no chapter
    information and would leak other chapters' content into the questions.
  * chapter_numbers None  -> every chapter's context is available; the caller keeps
    its normal retrieval on top.

A chapter that re-uses the concept but adds nothing contributes no text of its own;
it still counts as covering the concept, and the general description is the grounding.
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class ConceptScope:
    description: str          # the concept description to show the model
    grounding: str            # chapter-specific text ("" when there is none)
    covered: bool             # False = concept not taught in the requested chapters
    chapters: List[int]       # chapter numbers that contributed / cover it


def build_concept_scope(material: Dict[str, Any], chapter_numbers: Optional[List[int]]) -> ConceptScope:
    """`material` is get_concept_material_by_chapter's result (already filtered to
    `chapter_numbers` by the query, but filtered again here so this is correct for
    any input). An empty material dict (no such concept) is reported as not covered."""
    if not material:
        return ConceptScope("", "", False, [])
    description = (material.get("description") or "").strip()
    wanted = set(chapter_numbers) if chapter_numbers else None
    contexts = [
        c for c in material.get("contexts") or []
        if c.get("chapter_number") is not None and (wanted is None or c["chapter_number"] in wanted)
    ]
    chapters = sorted({c["chapter_number"] for c in contexts})
    if wanted is not None and not chapters:
        return ConceptScope(description, "", False, [])
    parts = [
        f"In chapter {c['chapter_number']}: {c['summary'].strip()}"
        for c in sorted(contexts, key=lambda c: c["chapter_number"])
        if (c.get("summary") or "").strip() and not c.get("adds_nothing")
    ]
    return ConceptScope(description, "\n".join(parts), True, chapters)
