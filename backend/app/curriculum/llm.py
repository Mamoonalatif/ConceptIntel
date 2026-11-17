"""One place for the curriculum package's model calls: same client, retries and
free-tier pacing as the rest of the app (outcomes.ai_service._call_json), plus the
Gemini free-tier throttle that function does not apply on its own."""
from typing import Any, Dict

from app.content_processing.generation_service import _throttle_for_free_tier
from app.outcomes.ai_service import _call_json


def call_json(system_prompt: str, user_content: str, max_tokens: int = 4000) -> Dict[str, Any]:
    """One JSON-mode completion. Raises RuntimeError on missing key, payment error or
    after 3 failed attempts (see _call_json)."""
    _throttle_for_free_tier()
    return _call_json(system_prompt, user_content, max_tokens=max_tokens)
