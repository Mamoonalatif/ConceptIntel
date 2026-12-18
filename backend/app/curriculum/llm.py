"""One place for the curriculum package's model calls: same client, retries and
free-tier pacing as the rest of the app (outcomes.ai_service._call_json), plus the
Gemini free-tier throttle that function does not apply on its own."""
import contextvars
import logging
import time
from typing import Any, Dict, Optional

from app.config import settings
from app.content_processing.generation_service import _throttle_for_free_tier
from app.outcomes.ai_service import _call_json


logger = logging.getLogger("conceptintel.curriculum.llm")
ROUNDS = 4            # each round is _call_json's own 3 attempts
ROUND_PAUSE_SECONDS = 20.0
CALL_TIMEOUT_SECONDS = 150.0   # a busy fallback model can take well over the default 60 s on a long chunk


def _concept_extra_body() -> Optional[Dict[str, Any]]:
    """Concept extraction ONLY: on Fireworks, ask a reasoning model (DeepSeek V4 flash) not to spend its output budget
    on thinking - with it on, long chunks came back empty (finish_reason=length). Every other AI feature keeps its
    normal settings. None = no override (other providers behave as before)."""
    if "fireworks.ai" not in (settings.OPENROUTER_BASE_URL or ""):
        return None
    effort = (settings.FIREWORKS_REASONING_EFFORT or "").strip()
    return {"reasoning_effort": effort} if effort else {}


class RunStopped(RuntimeError):
    """A run was stopped by its safety limits (token budget or repeated failures), not by a bug."""


class RunGuard:
    """Per-run safety net so a bad model, a wrong setting or an outage cannot quietly spend credit.

    * token budget: prompt + completion tokens of every call in the run (failed-validation replies are billed too)
    * failure stop: this many failed rounds in a row with no success in between ends the run
    Both end it with RunStopped and a plain message; chunks that already finished stay in the extraction cache, so
    starting the run again continues where it stopped instead of paying for them twice."""

    def __init__(self, max_tokens: int, max_failed_rounds: int):
        self.max_tokens, self.max_failed_rounds = max_tokens, max_failed_rounds
        self.tokens = self.calls = self.failed_in_a_row = 0

    def add_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.tokens += int(prompt_tokens or 0) + int(completion_tokens or 0)
        self.calls += 1

    def check(self) -> None:
        if self.max_tokens and self.tokens >= self.max_tokens:
            raise RunStopped(
                f"Stopped to protect your AI credit: this run reached its limit of {self.max_tokens:,} tokens "
                f"({self.calls} AI calls). Chunks already finished are saved, so starting it again continues from there. "
                "The limit is RUN_MAX_TOKENS in backend/.env.")
        if self.max_failed_rounds and self.failed_in_a_row >= self.max_failed_rounds:
            raise RunStopped(
                f"Stopped to protect your AI credit: the AI failed {self.failed_in_a_row} times in a row with no success "
                "(a busy or misconfigured model, or no connection). Check the model name and key, then start it again; "
                "finished chunks are saved.")

    def summary(self) -> str:
        return f"{self.calls} AI calls, about {self.tokens:,} tokens"


_guard: "contextvars.ContextVar[Optional[RunGuard]]" = contextvars.ContextVar("run_guard", default=None)


def begin_run_guard() -> "tuple[RunGuard, contextvars.Token]":
    guard = RunGuard(settings.RUN_MAX_TOKENS, settings.RUN_MAX_FAILED_ROUNDS)
    return guard, _guard.set(guard)


def end_run_guard(token: "contextvars.Token") -> None:
    _guard.reset(token)


def call_json(system_prompt: str, user_content: str, max_tokens: int = 4000) -> Dict[str, Any]:
    """One JSON-mode completion. A chapter run makes dozens of these, and one slow or overloaded reply used to
    fail the whole run (and throw away every earlier chunk), so a failed call is retried after a pause before
    giving up. Raises RuntimeError on missing key / payment error straight away, or after every round failed."""
    last: Exception = RuntimeError("no attempt made")
    guard = _guard.get()
    for round_no in range(ROUNDS):
        if guard:
            guard.check()
        _throttle_for_free_tier()
        try:
            result = _call_json(system_prompt, user_content, max_tokens=max_tokens, timeout=CALL_TIMEOUT_SECONDS,
                                on_usage=guard.add_usage if guard else None,
                                extra_body=_concept_extra_body())
            if guard:
                guard.failed_in_a_row = 0
            return result
        except RuntimeError as e:
            last = e
            msg = str(e)
            if "not configured" in msg or "payment" in msg.lower() or "credit" in msg.lower():
                raise
            if guard:
                guard.failed_in_a_row += 1
                guard.check()  # raises RunStopped here instead of pausing and trying again
            logger.warning("AI call round %d/%d failed (%s); pausing %ds", round_no + 1, ROUNDS, msg[:120],
                           ROUND_PAUSE_SECONDS)
            time.sleep(ROUND_PAUSE_SECONDS)
    raise last
