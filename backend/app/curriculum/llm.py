"""One place for the curriculum package's model calls: same client, retries and
free-tier pacing as the rest of the app (outcomes.ai_service._call_json), plus the
Gemini free-tier throttle that function does not apply on its own."""
import logging
import time
from typing import Any, Dict

from app.content_processing.generation_service import _throttle_for_free_tier
from app.outcomes.ai_service import _call_json


logger = logging.getLogger("conceptintel.curriculum.llm")
ROUNDS = 4            # each round is _call_json's own 3 attempts
ROUND_PAUSE_SECONDS = 20.0
CALL_TIMEOUT_SECONDS = 150.0   # a busy fallback model can take well over the default 60 s on a long chunk


def call_json(system_prompt: str, user_content: str, max_tokens: int = 4000) -> Dict[str, Any]:
    """One JSON-mode completion. A chapter run makes dozens of these, and one slow or overloaded reply used to
    fail the whole run (and throw away every earlier chunk), so a failed call is retried after a pause before
    giving up. Raises RuntimeError on missing key / payment error straight away, or after every round failed."""
    last: Exception = RuntimeError("no attempt made")
    for round_no in range(ROUNDS):
        _throttle_for_free_tier()
        try:
            return _call_json(system_prompt, user_content, max_tokens=max_tokens, timeout=CALL_TIMEOUT_SECONDS)
        except RuntimeError as e:
            last = e
            msg = str(e)
            if "not configured" in msg or "payment" in msg.lower() or "credit" in msg.lower():
                raise
            logger.warning("AI call round %d/%d failed (%s); pausing %ds", round_no + 1, ROUNDS, msg[:120],
                           ROUND_PAUSE_SECONDS)
            time.sleep(ROUND_PAUSE_SECONDS)
    raise last
