"""Extraction entry points: run the LLM over text chunks and return structured concepts.

`clean_and_structure_chunk` extracts concepts from one chunk (cached, 3 attempts);
`structure_full_text` chunks a whole document and runs it chunk by chunk, feeding the
names discovered so far back in as "already existing".

`_get_client` and `_throttle_for_free_tier` are deliberately looked up through the
`app.content_processing.generation_service` package at call time (not imported by name),
so patching them on the package - the historic location - still takes effect here.
"""
import json
import logging
import time
from typing import Any, Dict, List, Optional

from app.config import settings
from app.core.cache import cache, content_hash
from app.observability import trace_ai_call
from app.rag.chunking import chunk_document
from app.content_processing import generation_service as _pkg
from app.content_processing.generation_service.client import _extract_retry_delay_seconds, _reasoning_extra_body
from app.content_processing.generation_service.errors import openrouter_payment_error_message
from app.content_processing.generation_service.prompts import _build_system_prompt
from app.content_processing.generation_service.sanitize import _sanitize_extraction

logger = logging.getLogger("conceptintel.generation")


@trace_ai_call("concept-extraction")
def clean_and_structure_chunk(
    chunk: str,
    course_name: str,
    course_code: Optional[str] = None,
    teacher_notes: Optional[str] = None,
    existing_concept_names: Optional[List[str]] = None,
    course_outline: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Calls the configured generation model (settings.GENERATION_MODEL, via OpenRouter
    or Google directly under GEMINI_DIRECT) to clean OCR/typo noise and extract
    structured concepts from one text chunk, scoped to a specific course and
    grounded against that course's already-existing concepts. Results are cached by
    content hash so retrying a failed pipeline run, or re-uploading the same
    material, doesn't re-spend tokens.
    """
    # course_code and course_outline are part of the key because both change the
    # system prompt - omitting course_code previously meant editing a course's code
    # returned a stale extraction.
    cache_key = (
        "genai:extract:"
        + content_hash(
            chunk,
            course_name,
            course_code or "",
            teacher_notes or "",
            ",".join(existing_concept_names or []),
            course_outline or "",
        )
    )
    cached = cache.get_json(cache_key)
    if cached is not None:
        logger.info("Concept extraction cache hit for chunk (len=%d)", len(chunk))
        return cached

    client = _pkg._get_client()
    if client is None:
        raise RuntimeError(
            "OPENROUTER_API_KEY is not configured - set it in backend/.env to run the "
            "content processing pipeline. See https://openrouter.ai/keys."
        )

    system_prompt = _build_system_prompt(course_name, course_code, existing_concept_names, course_outline)

    user_content = f"Analyze this educational content and extract concepts:\n\n{chunk}"
    if teacher_notes:
        user_content += f"\n\nTeacher-provided context/instructions:\n{teacher_notes}"

    # Free-tier OpenRouter models have been observed occasionally returning
    # malformed/truncated JSON despite response_format={"type": "json_object"} -
    # that's a request hint, not a hard guarantee on every provider. Retry a few
    # times before giving up, since a repeat call with the same input frequently
    # succeeds where the first one didn't.
    last_error = None
    for attempt in range(3):
        try:
            _pkg._throttle_for_free_tier()
            started = time.monotonic()
            logger.warning("Generation request starting (attempt %d/3, model=%s)", attempt + 1, settings.GENERATION_MODEL)
            response = client.chat.completions.create(
                model=settings.GENERATION_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
                temperature=0.15,
                # A reasoning model (Kimi's k2.5 was the one that surfaced this)
                # spends tokens on internal "thinking" (reasoning_details) BEFORE
                # the actual answer. With max_tokens=4000 (tuned for an older,
                # non-reasoning model), a long chunk's reasoning alone could consume the whole budget,
                # leaving finish_reason="length" and message.content=None - the
                # exact "JSON object must be str... not NoneType" crash this was
                # hitting on every single attempt (not a transient fluke, so all 3
                # retries failed identically and burned tokens for nothing).
                # extra_body excludes reasoning tokens entirely for this call
                # (concept extraction needs a direct JSON answer, not chain-of-
                # thought) - max_tokens is also raised as a safety margin in case
                # a provider ignores that hint.
                max_tokens=8000,
                timeout=60.0,
                extra_body=_reasoning_extra_body(),
            )
            logger.warning("Generation request finished in %.1fs", time.monotonic() - started)
            raw_content = response.choices[0].message.content
            if not raw_content:
                raise ValueError(
                    f"Model returned empty content (finish_reason={response.choices[0].finish_reason}) - "
                    "likely ran out of tokens before producing an answer."
                )
            data = _sanitize_extraction(json.loads(raw_content))
            cache.set_json(cache_key, data)
            return data
        except (json.JSONDecodeError, ValueError) as e:
            last_error = e
            logger.warning("Generation model returned malformed/empty content on attempt %d/3: %s", attempt + 1, str(e))
        except Exception as e:
            payment_message = openrouter_payment_error_message(e)
            if payment_message:
                raise RuntimeError(payment_message) from e
            last_error = e
            if getattr(e, "status_code", None) == 429:
                # A genuine 429 means the per-minute quota is already blown for
                # this window - retrying immediately (the previous behavior) just
                # burns the attempt on the same still-exhausted quota. Sleep for
                # what the server actually told us to wait (RetryInfo.retryDelay)
                # instead of guessing, then retry for real.
                delay = _extract_retry_delay_seconds(e)
                logger.warning(
                    "Generation API call rate-limited on attempt %d/3, waiting %.1fs before retry: %s",
                    attempt + 1, delay, str(e),
                )
                if attempt < 2:
                    time.sleep(delay)
            else:
                # Covers timeouts and other transient API/network errors - same
                # rationale as the JSON case: a repeat call frequently succeeds.
                logger.warning("Generation API call failed on attempt %d/3: %s: %s", attempt + 1, type(e).__name__, str(e))

    raise RuntimeError(f"Generation call failed after 3 attempts: {last_error}")


def structure_full_text(
    text: str,
    course_name: str,
    course_code: Optional[str] = None,
    teacher_notes: Optional[str] = None,
    existing_concept_names: Optional[List[str]] = None,
    course_outline: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Chunks the full extracted text (token-aware, via app/rag/chunking.py - the same
    chunker used for RAG, better boundaries than a naive char-count split) and runs
    clean_and_structure_chunk over each chunk, returning the raw list of per-chunk
    extraction results (concepts may repeat/overlap across chunks - deduplication
    happens later, when diffing against the existing catalog graph).
    """
    if not text.strip():
        return []

    chunks = chunk_document(text)
    logger.info("Structuring %d chunk(s) via %s for course '%s'", len(chunks), settings.GENERATION_MODEL, course_name)

    # Names accumulate across chunks. Each chunk used to be extracted blind to every
    # other chunk, so a concept spanning three chunks came back three times under
    # three spellings ("Functions", "Functions in C", "Defining Functions") and all
    # three survived into the graph as separate nodes. Feeding names discovered so far
    # back in as "already existing" makes the model reuse the canonical name and
    # reference it as a prerequisite instead of re-proposing it.
    known_names: List[str] = list(existing_concept_names or [])
    known_lower = {n.strip().lower() for n in known_names}

    results = []
    for i, chunk in enumerate(chunks):
        try:
            result = clean_and_structure_chunk(
                chunk.text, course_name, course_code, teacher_notes, known_names, course_outline
            )
        except Exception as e:
            logger.error("Concept extraction failed for chunk %d/%d: %s", i + 1, len(chunks), str(e))
            raise

        for c in result.get("concepts", []):
            name = (c.get("name") or "").strip()
            if name and name.lower() not in known_lower:
                known_names.append(name)
                known_lower.add(name.lower())
        results.append(result)

    logger.info(
        "Extraction produced %d distinct concept name(s) across %d chunk(s)",
        len(known_names) - len(existing_concept_names or []), len(chunks),
    )
    return results
