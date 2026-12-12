"""Langfuse tracing for AI/LLM calls - prompt, response, latency, and cost logged
for every call, so a teacher/supervisor can review exactly what the AI generated and
why (transparency requirement from the proposal).

Configured via LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY (free tier at
https://cloud.langfuse.com, or self-hosted - set LANGFUSE_HOST accordingly). If
unset, tracing is a no-op - no call site needs to know or care whether it's
configured, matching every other optional integration in this codebase (email,
Google sign-in, image captioning).
"""
import logging

from app.config import settings

logger = logging.getLogger("conceptintel")

LANGFUSE_PUBLIC_KEY = settings.LANGFUSE_PUBLIC_KEY
LANGFUSE_SECRET_KEY = settings.LANGFUSE_SECRET_KEY
LANGFUSE_HOST = settings.LANGFUSE_HOST

is_configured = bool(LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY)

if not is_configured:
    logger.info("Langfuse not configured (LANGFUSE_PUBLIC_KEY/SECRET_KEY unset) - AI call tracing disabled.")


def trace_ai_call(name: str, as_type: str = "generation"):
    """Decorator for any function that makes an LLM/embedding call. No-ops entirely
    if Langfuse isn't configured, so this is always safe to apply."""
    if not is_configured:
        def noop_decorator(fn):
            return fn
        return noop_decorator

    # Correct import path for this SDK version (2.x) - `from langfuse import observe`
    # doesn't exist here despite appearing in some docs/examples; that's what was
    # crashing the whole backend on startup.
    from langfuse.decorators import observe
    return observe(name=name, as_type=as_type)


_client = None


def _lf_client():
    """One shared Langfuse client (it batches and flushes in a background thread)."""
    global _client
    if _client is None:
        from langfuse import Langfuse
        _client = Langfuse(public_key=LANGFUSE_PUBLIC_KEY, secret_key=LANGFUSE_SECRET_KEY, host=LANGFUSE_HOST)
    return _client


def record_generation(model, messages, response, started_at, ended_at, error=None) -> None:
    """Logs one chat-completion call to Langfuse with model, input, output, token usage and latency.

    Called from the shared client wrapper so EVERY LLM call is covered (games, schedule, lecture
    notes, extraction ...) without decorating each call site. Inside a @trace_ai_call function it
    attaches to that trace; otherwise it starts its own. Never raises: tracing must not break a call.
    """
    if not is_configured:
        return
    try:
        trace_id = parent_id = None
        try:
            from langfuse.decorators import langfuse_context
            trace_id = langfuse_context.get_current_trace_id()
            parent_id = langfuse_context.get_current_observation_id()
        except Exception:  # noqa: BLE001 - no active decorated context
            pass
        usage = getattr(response, "usage", None)
        output = None
        if response is not None:
            try:
                output = response.choices[0].message.content
            except Exception:  # noqa: BLE001
                output = None
        _lf_client().generation(
            trace_id=trace_id, parent_observation_id=parent_id,
            name="llm-call", model=model, input=messages, output=output if error is None else str(error),
            usage={"input": getattr(usage, "prompt_tokens", None), "output": getattr(usage, "completion_tokens", None)}
            if usage else None,
            start_time=started_at, end_time=ended_at,
            level="ERROR" if error is not None else "DEFAULT",
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("Langfuse generation logging skipped: %s", e)
