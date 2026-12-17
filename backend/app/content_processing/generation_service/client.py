"""LLM client and provider setup shared by every AI call in the backend.

Covers the OpenAI-SDK client factory (OpenRouter, or Google directly under GEMINI_DIRECT),
the Gemini model-fallback wrapper, the OpenRouter-only `reasoning` extra_body helper, the
free-tier request throttle and the 429 retry-delay parser.
"""
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from openai import OpenAI

from app.config import settings
from app.observability import record_generation

logger = logging.getLogger("conceptintel.generation")

# Google's OpenAI-compatible endpoint (see
# https://ai.google.dev/gemini-api/docs/openai) - the ONLY base_url that actually
# draws against Google AI Studio's free-tier quota; OpenRouter serves the same
# Gemini models but always at its own paid per-token rate. Fixed, not deployment-
# specific, so it isn't an env var like OPENROUTER_BASE_URL.
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


def _get_client() -> Optional[OpenAI]:
    # See config.py GEMINI_DIRECT - calls Google directly (and its free tier) when
    # enabled, instead of OpenRouter's paid rate for the same model.
    """Returns an OpenAI-SDK client for the active provider, or None if no usable API key is configured."""
    if settings.GEMINI_DIRECT:
        if not settings.GEMINI_API_KEY or settings.GEMINI_API_KEY.startswith("your_"):
            return None
        return _with_model_fallback(
            OpenAI(api_key=settings.GEMINI_API_KEY, base_url=GEMINI_OPENAI_BASE_URL, timeout=60.0)
        )
    if not settings.OPENROUTER_API_KEY or settings.OPENROUTER_API_KEY.startswith("your_"):
        return None
    # Explicit timeout - the openai SDK's default (600s) means a slow/hung free-tier
    # model can stall a pipeline run for ten minutes before anything notices. 60s is
    # generous for a single chunk's completion while still failing fast enough that
    # the retry loop below actually gets a chance to try again.
    return OpenAI(api_key=settings.OPENROUTER_API_KEY, base_url=settings.OPENROUTER_BASE_URL, timeout=60.0)


def _with_model_fallback(client: OpenAI) -> OpenAI:
    """Make every chat completion on the Google free tier survive one model running out.

    Google's free quotas (500 requests/day, per-minute caps, "high demand" 503s) are
    enforced PER MODEL, so when GENERATION_MODEL is exhausted a different Gemini model
    on the same key usually still answers. Wrapping the client here fixes grading, quiz
    generation, the assistant and everything else at once instead of per call site.
    Only busy/quota errors trigger a switch; real errors (bad key, bad request) still
    raise immediately."""
    fallbacks = [m.strip() for m in (getattr(settings, "GAME_FALLBACK_MODELS", "") or "").split(",") if m.strip()]
    original = client.chat.completions.create
    busy = (429, 500, 502, 503, 504)
    # model -> time.monotonic() until which it is skipped. A model that just answered 503 is very likely still
    # overloaded, so trying it first on every call wasted a round trip each time (hundreds per run).
    skip_until: dict = {}
    SKIP_SECONDS = 180.0

    def create(*args, **kwargs):
        # Every call is logged to Langfuse (no-op when unconfigured) with model, tokens and latency.
        started = datetime.now(timezone.utc)
        wanted = kwargs.get("model")
        if wanted and skip_until.get(wanted, 0) > time.monotonic():
            for alt in fallbacks:
                if alt != wanted and skip_until.get(alt, 0) <= time.monotonic():
                    kwargs = {**kwargs, "model": alt}
                    break
        try:
            response = original(*args, **kwargs)
            record_generation(kwargs.get("model"), kwargs.get("messages"), response, started, datetime.now(timezone.utc))
            return response
        except Exception as exc:  # noqa: BLE001
            record_generation(kwargs.get("model"), kwargs.get("messages"), None, started, datetime.now(timezone.utc), error=exc)
            if getattr(exc, "status_code", None) not in busy:
                raise
            primary = kwargs.get("model")
            skip_until[primary] = time.monotonic() + SKIP_SECONDS
            last = exc
            for model in fallbacks:
                if model == primary:
                    continue
                logger.warning("Model %s unavailable (%s); retrying on %s.", primary,
                               getattr(exc, "status_code", "?"), model)
                try:
                    return original(*args, **{**kwargs, "model": model})
                except Exception as inner:  # noqa: BLE001
                    if getattr(inner, "status_code", None) not in busy + (404,):
                        raise
                    skip_until[model] = time.monotonic() + SKIP_SECONDS
                    last = inner
            raise last

    client.chat.completions.create = create  # type: ignore[method-assign]
    return client


def _reasoning_extra_body() -> dict:
    """The `reasoning` field (used everywhere in this codebase to turn off a
    reasoning model's chain-of-thought token spend, since every call here wants a
    direct answer, not visible thinking) is an OpenRouter-specific extension, not a
    real OpenAI or Gemini API field. Google's OpenAI-compatible endpoint validates
    the request body strictly and 400s on any field it doesn't recognize
    ('Unknown name "reasoning": Cannot find field') - confirmed by an actual call,
    not assumed. Every call site must build extra_body through this helper instead
    of hardcoding the literal dict, so GEMINI_DIRECT doesn't break every single one
    of them at once."""
    if settings.GEMINI_DIRECT or "fireworks.ai" in (settings.OPENROUTER_BASE_URL or ""):
        return {}
    return {"reasoning": {"exclude": True}}


# Google AI Studio's free tier caps gemini-3.5-flash-lite at 15 requests/minute
# PER PROJECT (confirmed live: "Quota exceeded ... limit: 15 ... Please retry in
# 4.65s"). Nothing before this enforced any spacing between calls - a multi-chunk
# job (knowledge-graph extraction is the worst case: one call per chunk, fired
# back-to-back with zero delay, plus its own 3 retries with no backoff either)
# could burn through 15 requests in a couple of seconds and then fail outright.
# 4.5s between calls keeps 60s/4.5s ≈ 13 requests/minute - under the cap with
# margin, rather than exactly at it. Only applies under GEMINI_DIRECT; OpenRouter
# has its own, much higher limits this app hasn't hit.
_GEMINI_FREE_TIER_MIN_INTERVAL_SECONDS = 4.5
_last_gemini_call_lock = threading.Lock()
_last_gemini_call_at = 0.0


def _throttle_for_free_tier() -> None:
    """Blocks just long enough to keep this process's Gemini calls under the
    free-tier per-minute cap. Call this immediately before every
    client.chat.completions.create() that might hit GEMINI_DIRECT. A no-op when
    GEMINI_DIRECT is off."""
    if not settings.GEMINI_DIRECT:
        return
    global _last_gemini_call_at
    with _last_gemini_call_lock:
        wait = settings.GEMINI_MIN_INTERVAL_SECONDS - (time.monotonic() - _last_gemini_call_at)
        if wait > 0:
            time.sleep(wait)
        _last_gemini_call_at = time.monotonic()


def _extract_retry_delay_seconds(error: Exception, default: float = 20.0) -> float:
    """Pulls the server-suggested wait out of a 429's error body (Gemini's
    RetryInfo.retryDelay, e.g. "4s") instead of guessing - falls back to a
    conservative fixed delay when the shape doesn't match (a different provider,
    a changed error format, etc.). Used only when a 429 actually happens - the
    pacing in _throttle_for_free_tier above is what avoids needing this most of
    the time."""
    match = re.search(r"retryDelay['\"]?\s*:\s*['\"]?(\d+(?:\.\d+)?)s?", str(error))
    if match:
        try:
            return max(float(match.group(1)), 1.0) + 1.0  # +1s safety margin
        except ValueError:
            pass
    return default
