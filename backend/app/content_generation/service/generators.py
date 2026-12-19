"""Per-content-type generators for course learning material.

Each function builds the prompts (see composition.py) and calls the model:
  generate_flashcards       - flashcard set, validated against FlashcardOut
  generate_mcq              - MCQs / quiz (or imports an existing paper), validated against MCQOut
  generate_study_guide      - structured study guide, validated against StudyGuideOut
  generate_assignment       - assignment brief + grading rubric draft, validated against AssignmentDraftOut
  refine_assignment_draft   - one targeted AI edit of an existing assignment draft
"""
import json
import logging
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from app.config import settings
from app.content_processing.generation_service import openrouter_payment_error_message, _reasoning_extra_body
from app.content_generation.schemas import FlashcardOut, MCQOut, StudyGuideOut, AssignmentDraftOut, SlideOut
from app.content_generation.service.composition import (
    _compose_system_prompt, _compose_user_content, _target_clo_instruction, _clo_block,
)
from app.content_generation.service.helpers import _client_or_raise, _call_and_validate
from app.observability import trace_ai_call

logger = logging.getLogger("conceptintel.content_generation")


@trace_ai_call("content-generation-flashcards")
def generate_flashcards(
    concept_name: str,
    concept_description: str,
    count: int,
    difficulty: str = "Medium",
    rag_context: str = "",
    parent_concept: Optional[str] = None,
    parent_description: str = "",
    combine_with_parent: bool = False,
    course_outline: str = "",
    language: str = "English",
    source_text: str = "",
    clo: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Generates a set of flashcards for a concept; every card is validated against FlashcardOut."""
    system_prompt = _compose_system_prompt("flashcard", difficulty, bool(rag_context), bool(course_outline), language, bool(source_text))
    system_prompt += _target_clo_instruction(clo)
    user_content = _compose_user_content(
        concept_name, concept_description,
        f"Generate {count} flashcards covering the above.",
        source_text or rag_context, parent_concept, parent_description, combine_with_parent, course_outline,
    )
    cards = _call_and_validate(system_prompt, user_content, "cards", FlashcardOut)
    return {"cards": cards}


@trace_ai_call("content-generation-mcq")
def generate_mcq(
    concept_name: str,
    concept_description: str,
    count: int,
    difficulty: str = "Medium",
    rag_context: str = "",
    parent_concept: Optional[str] = None,
    parent_description: str = "",
    combine_with_parent: bool = False,
    course_outline: str = "",
    language: str = "English",
    source_text: str = "",
    question_styles: Optional[List[str]] = None,
    import_existing: bool = False,
    clo: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Generates (or imports from a supplied document) multiple-choice questions, validated against MCQOut."""
    system_prompt = _compose_system_prompt(
        "mcq", difficulty, bool(rag_context), bool(course_outline), language,
        bool(source_text), question_styles, import_existing,
    )
    system_prompt += _target_clo_instruction(clo)
    # Transcribing turns the count into a ceiling: a paper with six questions must
    # come back with six, not padded out to whatever number the composer defaulted to.
    task_line = (
        f"Transcribe the questions in the supplied source, up to {count} of them."
        if import_existing and source_text
        else f"Generate {count} multiple-choice questions covering the above."
    )
    user_content = _compose_user_content(
        concept_name, concept_description, task_line,
        source_text or rag_context, parent_concept, parent_description, combine_with_parent, course_outline,
    )
    questions = _call_and_validate(system_prompt, user_content, "questions", MCQOut)
    return {"questions": questions}


@trace_ai_call("content-generation-slides")
def generate_slides(
    concept_name: str,
    concept_description: str,
    count: int = 8,
    difficulty: str = "Medium",
    rag_context: str = "",
    parent_concept: Optional[str] = None,
    parent_description: str = "",
    combine_with_parent: bool = False,
    course_outline: str = "",
    language: str = "English",
    source_text: str = "",
    clo: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Generates a lecture slide deck for one concept; every slide is validated against SlideOut."""
    system_prompt = _compose_system_prompt("slides", difficulty, bool(rag_context), bool(course_outline), language, bool(source_text))
    system_prompt += _target_clo_instruction(clo)
    user_content = _compose_user_content(
        concept_name, concept_description,
        f"Make a deck of {count} slides covering the above.",
        source_text or rag_context, parent_concept, parent_description, combine_with_parent, course_outline,
    )
    slides = _call_and_validate(system_prompt, user_content, "slides", SlideOut, max_tokens=6000)
    return {"slides": slides}


@trace_ai_call("content-generation-study-guide")
def generate_study_guide(
    concept_name: str,
    concept_description: str,
    difficulty: str = "Medium",
    rag_context: str = "",
    parent_concept: Optional[str] = None,
    parent_description: str = "",
    combine_with_parent: bool = False,
    course_outline: str = "",
    language: str = "English",
    source_text: str = "",
    clo: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Generates a structured study guide for a concept, validated against StudyGuideOut."""
    system_prompt = _compose_system_prompt("study_guide", difficulty, bool(rag_context), bool(course_outline), language, bool(source_text))
    system_prompt += _target_clo_instruction(clo)
    user_content = _compose_user_content(
        concept_name, concept_description,
        "Write a study guide covering the above.",
        source_text or rag_context, parent_concept, parent_description, combine_with_parent, course_outline,
    )
    client = _client_or_raise()
    last_error = None
    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=settings.GENERATION_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
                temperature=0.4,
                # Raised from 2000: a guide now carries key terms, formulae, a
                # step-by-step worked example and common mistakes, and 2000 truncated
                # mid-JSON often enough to burn all three retries.
                max_tokens=3500,
                timeout=60.0,
                extra_body=_reasoning_extra_body(),
            )
            raw_content = response.choices[0].message.content
            if not raw_content:
                raise ValueError(f"Model returned empty content (finish_reason={response.choices[0].finish_reason}).")
            data = json.loads(raw_content)
            validated = StudyGuideOut.model_validate(data)
            return validated.model_dump()
        except (json.JSONDecodeError, ValidationError, ValueError) as e:
            last_error = e
            logger.warning("Study guide generation attempt %d/3 failed validation: %s", attempt + 1, str(e))
        except Exception as e:
            payment_message = openrouter_payment_error_message(e)
            if payment_message:
                raise RuntimeError(payment_message) from e
            last_error = e
            logger.warning("Study guide generation attempt %d/3 failed: %s: %s", attempt + 1, type(e).__name__, str(e))

    raise RuntimeError(f"Study guide generation failed after 3 attempts: {last_error}")


@trace_ai_call("content-generation-assignment")
def generate_assignment(
    concept_name: str,
    concept_description: str,
    difficulty: str = "Medium",
    rag_context: str = "",
    parent_concept: Optional[str] = None,
    parent_description: str = "",
    combine_with_parent: bool = False,
    course_outline: str = "",
    language: str = "English",
    source_text: str = "",
    clos: Optional[List[Dict[str, str]]] = None,
    criteria_count: Optional[int] = None,
    focus_clos: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Drafts a full assignment - brief + grading rubric together - for one
    concept, the same RAG-grounded, teacher-reviewed pattern as every other
    content type here. Returns an AssignmentDraftOut-shaped dict; nothing is a
    real Assignment/Rubric row until the teacher approves it via the
    "create assignment" action (see content_generation/routes.py)."""
    system_prompt = _compose_system_prompt("assignment", difficulty, bool(rag_context), bool(course_outline), language, bool(source_text))
    system_prompt += f"\n\nCourse Learning Outcomes (CLOs) available to tag criteria against:\n{_clo_block(clos or [])}"
    if focus_clos:
        system_prompt += (
            "\n\nTARGET OUTCOMES: the teacher chose these CLOs for this assignment: " + "; ".join(focus_clos) +
            ". Make the tasks and rubric cover EVERY one of them: each needs at least one task and at least one criterion tagged "
            "with its exact code. Do not tag criteria with any other CLO."
        )
    if criteria_count:
        system_prompt += (
            f"\n\nCRITERION COUNT: The teacher asked for exactly {max(1, int(criteria_count))} "
            f"grading criteria - override the '3-6' guidance above and produce exactly that many."
        )
    user_content = _compose_user_content(
        concept_name, concept_description,
        "Design the assignment brief and grading rubric covering the above.",
        source_text or rag_context, parent_concept, parent_description, combine_with_parent, course_outline,
    )
    client = _client_or_raise()
    last_error = None
    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=settings.GENERATION_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
                temperature=0.35,
                max_tokens=6000,
                timeout=120.0,
                extra_body=_reasoning_extra_body(),
            )
            raw_content = response.choices[0].message.content
            if not raw_content:
                raise ValueError(f"Model returned empty content (finish_reason={response.choices[0].finish_reason}).")
            data = json.loads(raw_content)
            validated = AssignmentDraftOut.model_validate(data)
            return validated.model_dump()
        except (json.JSONDecodeError, ValidationError, ValueError) as e:
            last_error = e
            logger.warning("Assignment draft generation attempt %d/3 failed validation: %s", attempt + 1, str(e))
        except Exception as e:
            payment_message = openrouter_payment_error_message(e)
            if payment_message:
                raise RuntimeError(payment_message) from e
            last_error = e
            logger.warning("Assignment draft generation attempt %d/3 failed: %s: %s", attempt + 1, type(e).__name__, str(e))

    raise RuntimeError(f"Assignment draft generation failed after 3 attempts: {last_error}")


@trace_ai_call("content-generation-assignment-refine")
def refine_assignment_draft(current_draft: Dict[str, Any], instruction: str) -> Dict[str, Any]:
    """Applies one targeted refinement instruction to an existing AI-drafted
    assignment (title/instructions/points/criteria) before it's approved into a
    real Assignment - e.g. "add a criterion for citations", "make the brief
    shorter". A small, targeted edit, not a regeneration: does not re-run RAG
    retrieval, and is told to preserve everything the instruction doesn't target.
    Returns a dict re-validated by the caller against AssignmentDraftOut."""
    system_prompt = (
        "You are editing an existing AI-drafted university assignment (brief + "
        "grading rubric) based on a specific instruction from the teacher. "
        "Preserve every field and every criterion the instruction does not "
        "target - do not rewrite, reorder, or drop anything unrelated. Make only "
        "the requested change, then return the FULL resulting draft in the same "
        "shape as the input.\n\n"
        "Respond ONLY with JSON in this exact format:\n"
        '{"title": "...", "objectives": ["..."], "instructions": "...", "points": 50,\n'
        ' "tasks": [{"title": "...", "description": "...", "marks": 25}],\n'
        ' "submission_guidelines": ["..."],\n'
        ' "criteria": [{"title": "...", "description": "...", "max_points": 30, "clo_code": null,\n'
        '   "levels": [{"label": "Excellent", "points": 30, "description": "..."}]}]}'
    )
    user_content = (
        f"Current draft:\n{json.dumps(current_draft, indent=2)}\n\n"
        f"Instruction: {instruction.strip()}"
    )

    client = _client_or_raise()
    last_error = None
    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=settings.GENERATION_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
                temperature=0.3,
                max_tokens=6000,
                timeout=120.0,
                extra_body=_reasoning_extra_body(),
            )
            raw_content = response.choices[0].message.content
            if not raw_content:
                raise ValueError(f"Model returned empty content (finish_reason={response.choices[0].finish_reason}).")
            data = json.loads(raw_content)
            validated = AssignmentDraftOut.model_validate(data)
            return validated.model_dump()
        except (json.JSONDecodeError, ValidationError, ValueError) as e:
            last_error = e
            logger.warning("Assignment draft refine attempt %d/3 failed validation: %s", attempt + 1, str(e))
        except Exception as e:
            payment_message = openrouter_payment_error_message(e)
            if payment_message:
                raise RuntimeError(payment_message) from e
            last_error = e
            logger.warning("Assignment draft refine attempt %d/3 failed: %s: %s", attempt + 1, type(e).__name__, str(e))

    raise RuntimeError(f"Assignment draft refine failed after 3 attempts: {last_error}")
