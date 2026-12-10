"""Shared model-call helpers for the content generators.

`_client_or_raise` returns the shared AI client (or a clear error when no API key is
configured); `_call_and_validate` calls the model, parses the JSON and validates every
list item against a pydantic schema, retrying up to 3 times.

`_get_client` is looked up through the `app.content_generation.service` package at call
time, so patching it there (its historic location) still takes effect.
"""
import json
import logging
import time
from typing import Any, Dict, List

from pydantic import ValidationError

from app.config import settings
from app.content_processing.generation_service import openrouter_payment_error_message, _reasoning_extra_body
from app.content_generation import service as _pkg

logger = logging.getLogger("conceptintel.content_generation")


def _client_or_raise():
    """Returns the shared AI client or raises a clear error if no API key is configured."""
    client = _pkg._get_client()
    if client is None:
        raise RuntimeError(
            "OPENROUTER_API_KEY is not configured - set it in backend/.env to enable "
            "content generation. See https://openrouter.ai/keys."
        )
    return client


def _call_and_validate(
    system_prompt: str, user_content: str, list_key: str, item_cls, max_tokens: int = 4000,
) -> List[Dict[str, Any]]:
    """Calls the model, parses JSON, and validates every item in the list against
    item_cls (pydantic). Retries the whole call (not just re-parsing) up to 3 times
    if the response is malformed JSON OR fails schema validation - a repeat call
    with the same prompt frequently produces a well-formed response even when the
    first didn't, same pattern as generation_service.clean_and_structure_chunk."""
    client = _client_or_raise()
    last_error = None
    for attempt in range(3):
        try:
            started = time.monotonic()
            response = client.chat.completions.create(
                model=settings.GENERATION_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
                temperature=0.4,
                # A reasoning model spends tokens on internal thinking - excluded here so it answers
                # directly instead of spending the token budget on internal
                # "thinking" first (which could exhaust max_tokens before ever
                # emitting content, leaving message.content=None).
                max_tokens=max_tokens,
                timeout=60.0,
                extra_body=_reasoning_extra_body(),
            )
            logger.info("Content generation call finished in %.1fs (attempt %d/3)", time.monotonic() - started, attempt + 1)
            raw_content = response.choices[0].message.content
            if not raw_content:
                raise ValueError(f"Model returned empty content (finish_reason={response.choices[0].finish_reason}).")
            data = json.loads(raw_content)
            items = data.get(list_key, [])
            if not items:
                raise ValueError(f"Model response had no '{list_key}' items")
            validated = [item_cls.model_validate(item) for item in items]
            return [v.model_dump() for v in validated]
        except (json.JSONDecodeError, ValidationError, ValueError) as e:
            last_error = e
            logger.warning("Content generation attempt %d/3 failed validation: %s", attempt + 1, str(e))
        except Exception as e:
            payment_message = openrouter_payment_error_message(e)
            if payment_message:
                raise RuntimeError(payment_message) from e
            last_error = e
            logger.warning("Content generation attempt %d/3 failed: %s: %s", attempt + 1, type(e).__name__, str(e))

    raise RuntimeError(f"Content generation failed after 3 attempts: {last_error}")
