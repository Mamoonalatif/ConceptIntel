"""AI concept extraction and the shared LLM client factory.

Package layout (every public/private name that other modules import is re-exported here,
so `from app.content_processing.generation_service import X` keeps working):

  errors.py      OpenRouter 402 messages + helpers
  prompts.py     SYSTEM_PROMPT_TEMPLATE and _build_system_prompt
  client.py      _get_client, model fallback, _reasoning_extra_body, free-tier throttle
  names.py       junk blacklist, normalize_concept_name, _dedup_key, _is_never_a_concept
  sanitize.py    _sanitize_extraction, _enforce_difficulty
  extraction.py  clean_and_structure_chunk, structure_full_text
"""
from app.content_processing.generation_service.errors import (  # noqa: F401
    BUDGET_EXHAUSTED_MESSAGE,
    INSUFFICIENT_CREDITS_MESSAGE,
    is_budget_exhausted_error,
    openrouter_payment_error_message,
)
from app.content_processing.generation_service.prompts import (  # noqa: F401
    SYSTEM_PROMPT_TEMPLATE,
    _build_system_prompt,
)
from app.content_processing.generation_service.client import (  # noqa: F401
    GEMINI_OPENAI_BASE_URL,
    _GEMINI_FREE_TIER_MIN_INTERVAL_SECONDS,
    _extract_retry_delay_seconds,
    _get_client,
    _reasoning_extra_body,
    _throttle_for_free_tier,
    _with_model_fallback,
)
from app.content_processing.generation_service.names import (  # noqa: F401
    _NEVER_A_CONCEPT,
    _NEVER_A_CONCEPT_PATTERNS,
    _NON_ALNUM,
    _WS_RUN,
    _dedup_key,
    _is_never_a_concept,
    normalize_concept_name,
)
from app.content_processing.generation_service.sanitize import (  # noqa: F401
    _DIFF_NAME,
    _DIFF_RANK,
    _enforce_difficulty,
    _sanitize_extraction,
)
from app.content_processing.generation_service.extraction import (  # noqa: F401
    clean_and_structure_chunk,
    structure_full_text,
)
