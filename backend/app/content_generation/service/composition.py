"""Prompt composition: turns request parameters into the system and user turns.

`_compose_system_prompt` / `_compose_user_content` assemble the two turns from the
fragments in prompts.py; the CLO helpers format Course Learning Outcomes for prompts
(one teacher-picked target CLO, the CLO list for assignment criteria, or the CLOs linked
to a concept).
"""
from typing import Dict, List, Optional

from app.core.difficulty import normalize_difficulty
from app.content_generation.service.prompts import (
    _DIFFICULTY_GUIDANCE, _GROUNDING_INSTRUCTION, _IMPORT_INSTRUCTION, _OUTLINE_INSTRUCTION,
    _SOURCE_TEXT_INSTRUCTION, _SYSTEM_PROMPTS, _language_instruction, _question_style_instruction,
)


def _compose_system_prompt(
    kind: str, difficulty: str, has_context: bool, has_outline: bool = False,
    language: str = "English", has_source_text: bool = False,
    question_styles: Optional[List[str]] = None, import_existing: bool = False,
) -> str:
    """Assembles the system turn.

    Order matters: task, then difficulty, then STYLES, then SCOPE (the outline), then
    SOURCE, then LANGUAGE. Difficulty and styles sit together because both shape the
    item itself. Scope before source because the outline decides whether a topic
    belongs at all, while the material only decides how it should be phrased - a
    retrieved passage must never pull the material outside the syllabus. Language goes
    last so it applies to everything above it.
    """
    parts = [_SYSTEM_PROMPTS[kind], "\n\n", _DIFFICULTY_GUIDANCE[normalize_difficulty(difficulty)]]
    # Only questions have styles; asking for "fill in the blank flashcards" would just
    # confuse the flashcard prompt, so the client's choice is ignored for other kinds.
    if question_styles and kind in ("mcq", "quiz"):
        parts.append(_question_style_instruction(question_styles))
    if has_outline:
        parts.append(_OUTLINE_INSTRUCTION)
    # A teacher-supplied document outranks the course's own retrieved material, so its
    # instruction REPLACES the grounding one rather than stacking with it - two
    # competing "prefer this source" rules would just muddy both.
    if has_source_text:
        parts.append(_SOURCE_TEXT_INSTRUCTION)
        # Transcribing an existing paper is a different job from writing from a
        # source, so it only applies when there is a source to transcribe.
        if import_existing and kind in ("mcq", "quiz"):
            parts.append(_IMPORT_INSTRUCTION)
    elif has_context:
        parts.append(_GROUNDING_INSTRUCTION)
    if language and language.strip().lower() != "english":
        parts.append(_language_instruction(language.strip()))
    return "".join(parts)


def _compose_user_content(
    concept_name: str,
    concept_description: str,
    task_line: str,
    rag_context: str = "",
    parent_concept: Optional[str] = None,
    parent_description: str = "",
    combine_with_parent: bool = False,
    course_outline: str = "",
) -> str:
    """Builds the user turn.

    parent_concept serves two very different purposes depending on combine_with_parent:

      False - ORIENTATION. The parent is named so the model knows what it may assume
              the student already has, but the material is about the concept alone.
              Without this note the model drifts into re-teaching the prerequisite.
      True  - SUBJECT. The material must cover both, integrated - the prerequisite as
              the foundation and the concept built on top, including items that only
              make sense if you hold both. This is the case a teacher wants when
              students are failing a topic because the thing underneath it never
              landed, and drilling either one alone would not fix it.
    """
    if combine_with_parent and parent_concept:
        blocks = [
            "This material must cover TWO linked concepts TOGETHER, as one integrated set:",
            f"  1. \"{parent_concept}\" - the prerequisite, i.e. the foundation.",
            (f"     Description: {parent_description}" if parent_description else ""),
            f"  2. \"{concept_name}\" - what builds on that foundation.",
            (f"     Description: {concept_description}" if concept_description else ""),
            "",
            "Integrate them; do not produce two separate topics bolted together:",
            f"- Establish \"{parent_concept}\" first, then show how \"{concept_name}\" depends on it.",
            f"- Roughly a third of the items should test \"{parent_concept}\" on its own, so a "
            f"student who is actually stuck on the foundation finds that out.",
            f"- At least one item must require CONNECTING the two - answerable only by someone "
            f"who holds both, not by someone who has memorised either in isolation.",
            "- Use consistent notation and terminology across both.",
        ]
        blocks = [b for b in blocks if b != ""]
    else:
        blocks = [f"Concept: {concept_name}"]
        if concept_description:
            blocks.append(f"Description: {concept_description}")
        if parent_concept:
            blocks.append(
                f"This concept builds on the prerequisite concept \"{parent_concept}\". "
                f"You may assume familiarity with it and may reference it, but the material "
                f"you produce must be about \"{concept_name}\", not about \"{parent_concept}\"."
            )

    # Scope before source, matching the system prompt's ordering: the outline decides
    # whether a topic belongs in this course at all, the excerpts only decide how it
    # should be worded.
    if course_outline:
        blocks.append(f"\nCourse outline (scope reference, not source material):\n\n{course_outline}")
    if rag_context:
        blocks.append(f"\nExcerpts from this course's uploaded material:\n\n{rag_context}")
    blocks.append(f"\n{task_line}")
    return "\n".join(blocks)


def _clo_block(clos: List[Dict[str, str]]) -> str:
    """Formats the course CLO list for the assignment prompt (or notes there are none)."""
    if not clos:
        return "(This course has no defined Course Learning Outcomes yet - leave clo_code null on every criterion.)"
    return "\n".join(f"- {c['code']}: {c['title']}" for c in clos)


def _clo_line(clo: Dict[str, str]) -> str:
    """Formats one CLO as "CODE: title - description" for prompts."""
    desc = f" - {clo['description']}" if clo.get("description") else ""
    return f"\"{clo['code']}: {clo['title']}\"{desc}"


def _target_clo_instruction(clo: Optional[Dict[str, str]]) -> str:
    """A single Course Learning Outcome the teacher explicitly picked for THIS item
    (flashcard set / quiz / study guide), e.g. via the "Link to CLO" dropdown. Kept
    separate from _clo_block (assignment's per-criterion tagging against the whole
    CLO list) because these generators produce one item meant to serve one chosen
    outcome, not several criteria each tagged independently."""
    if not clo:
        return ""
    return (
        "\n\nLEARNING OUTCOME TO TARGET:\n"
        f"This item is meant to help students meet the Course Learning Outcome "
        f"{_clo_line(clo)}. Write it so that answering or studying it correctly "
        "demonstrates progress toward THIS outcome specifically - not just general "
        "familiarity with the concept."
    )


def _concept_clos_instruction(clos: List[Dict[str, str]]) -> str:
    """The Course Learning Outcomes already linked to this concept in the graph
    (ConceptCLOMap, see app/outcomes/services.py) - informational context for
    concept-material generation, not a single teacher-picked target like above."""
    if not clos:
        return ""
    lines = "\n".join(f"- {_clo_line(c)}" for c in clos)
    return (
        "\n\nCOURSE LEARNING OUTCOMES THIS CONCEPT ADDRESSES:\n"
        f"{lines}\n"
        "Make sure the material actually equips a student to meet these outcomes - "
        "cover what they require, don't just mention them in passing."
    )
