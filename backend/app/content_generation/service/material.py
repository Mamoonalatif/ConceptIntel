"""Concept "teaching material" generation for the knowledge-graph node detail panel.

  generate_concept_material - full, RAG-grounded long-form material for one concept
  edit_concept_material     - one targeted edit of existing material text (no re-retrieval)
"""
import json
import logging
from typing import Optional, Dict, List

from app.config import settings
from app.content_processing.generation_service import openrouter_payment_error_message, _reasoning_extra_body
from app.content_generation.service.composition import _compose_system_prompt, _compose_user_content, _concept_clos_instruction
from app.content_generation.service.helpers import _client_or_raise
from app.observability import trace_ai_call

logger = logging.getLogger("conceptintel.content_generation")


@trace_ai_call("content-generation-concept-material")
def generate_concept_material(
    concept_name: str,
    concept_description: str,
    rag_context: str = "",
    course_outline: str = "",
    instruction: Optional[str] = None,
    clos: Optional[List[Dict[str, str]]] = None,
) -> str:
    """Generates the full, detailed teaching material for one concept node - the long-
    form field shown in the knowledge graph node detail panel, distinct from the
    short `description` field. Strictly grounded in `rag_context` (the course's own
    uploaded material, via app/rag/retrieval.py's retrieve_for_concept) using the same
    "answer only from provided context" discipline as GROUNDED_ANSWER_SYSTEM_PROMPT -
    hallucinated detailed material is a worse failure mode here than for flashcards,
    since a teacher may publish it near-verbatim. Result is a proposal only: the
    caller (knowledge_graph/routes.py) submits it through the same GraphEditProposal
    coordinator-approval flow as any other node edit."""
    system_prompt = _compose_system_prompt("material", "Medium", bool(rag_context), bool(course_outline))
    if not rag_context:
        system_prompt += (
            "\n\nNo course material excerpts were found for this concept. Say so is not "
            "an option here - write the material from your own subject-matter expertise "
            "instead, but keep it as accurate and standard as possible for the field."
        )
    else:
        system_prompt += (
            "\n\nGROUNDING: Base the material primarily on the excerpts below. You may "
            "supplement with standard subject-matter knowledge to make the explanation "
            "complete, but never contradict the excerpts, and prefer their terminology, "
            "notation and examples over generic ones."
        )
    system_prompt += _concept_clos_instruction(clos or [])
    task_line = "Write the full detailed teaching material covering the above."
    if instruction and instruction.strip():
        task_line += f" Additional instruction from the teacher: {instruction.strip()}"
    user_content = _compose_user_content(
        concept_name, concept_description, task_line, rag_context, course_outline=course_outline,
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
                timeout=90.0,
                extra_body=_reasoning_extra_body(),
            )
            raw_content = response.choices[0].message.content
            if not raw_content:
                raise ValueError(f"Model returned empty content (finish_reason={response.choices[0].finish_reason}).")
            data = json.loads(raw_content)
            material = (data.get("material") or "").strip()
            if not material:
                raise ValueError("Model response had no 'material' text")
            return material
        except (json.JSONDecodeError, ValueError) as e:
            last_error = e
            logger.warning("Concept material generation attempt %d/3 failed: %s", attempt + 1, str(e))
        except Exception as e:
            payment_message = openrouter_payment_error_message(e)
            if payment_message:
                raise RuntimeError(payment_message) from e
            last_error = e
            logger.warning("Concept material generation attempt %d/3 failed: %s: %s", attempt + 1, type(e).__name__, str(e))

    raise RuntimeError(f"Concept material generation failed after 3 attempts: {last_error}")


@trace_ai_call("content-generation-concept-material-edit")
def edit_concept_material(current_material: str, instruction: str) -> str:
    """Applies one targeted refinement to existing concept material text - a small
    edit, not a regeneration. Deliberately does NOT re-run RAG retrieval: the teacher
    is asking for a specific change to what's already there (e.g. "add a diagram
    description", "simplify the second paragraph"), not a fresh grounded rewrite."""
    system_prompt = (
        "You are editing an existing piece of university course material based on a "
        "specific instruction from the teacher. Preserve everything that the "
        "instruction does not target - do not rewrite, reorganize, or shorten "
        "unrelated parts. Make only the requested change, then return the FULL "
        "resulting text (not just the changed portion).\n\n"
        "Respond ONLY with JSON: {\"material\": \"... full updated markdown text ...\"}"
    )
    user_content = (
        f"Current material:\n\n{current_material}\n\n"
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
                timeout=90.0,
                extra_body=_reasoning_extra_body(),
            )
            raw_content = response.choices[0].message.content
            if not raw_content:
                raise ValueError(f"Model returned empty content (finish_reason={response.choices[0].finish_reason}).")
            data = json.loads(raw_content)
            material = (data.get("material") or "").strip()
            if not material:
                raise ValueError("Model response had no 'material' text")
            return material
        except (json.JSONDecodeError, ValueError) as e:
            last_error = e
            logger.warning("Concept material edit attempt %d/3 failed: %s", attempt + 1, str(e))
        except Exception as e:
            payment_message = openrouter_payment_error_message(e)
            if payment_message:
                raise RuntimeError(payment_message) from e
            last_error = e
            logger.warning("Concept material edit attempt %d/3 failed: %s: %s", attempt + 1, type(e).__name__, str(e))

    raise RuntimeError(f"Concept material edit failed after 3 attempts: {last_error}")
