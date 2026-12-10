"""Provider-error helpers shared by every AI call site.

Holds the user-facing messages for OpenRouter's two 402 payment errors (transient
concurrency budget vs. genuinely out of credits) and the helpers that recognise them,
so every retry loop can fail fast with a readable message instead of retrying a
guaranteed-identical failure.
"""
from typing import Optional

# Back-compat alias for the concurrency-budget message specifically - some
# callers import this name directly. Prefer openrouter_payment_error_message()
# in new code, which also covers the separate "actually out of credits" case.
BUDGET_EXHAUSTED_MESSAGE = (
    "The AI provider is temporarily over its concurrent-request budget for this "
    "account. This clears on its own within a couple of minutes as other requests "
    "finish - please try again shortly, or add credits at "
    "https://openrouter.ai/settings/credits to raise the limit."
)

INSUFFICIENT_CREDITS_MESSAGE = (
    "This AI account is out of OpenRouter credit (or its remaining balance can't "
    "cover this request). Add credits at https://openrouter.ai/settings/credits, "
    "switch GENERATION_MODEL to a free OpenRouter model, or set GEMINI_DIRECT=true "
    "in backend/.env to use Google's free tier instead."
)


def is_budget_exhausted_error(e: Exception) -> bool:
    """True for OpenRouter's 402 'in-flight budget exhausted' response
    specifically - the transient concurrency ceiling, not a genuinely empty
    balance (see openrouter_payment_error_message for both cases together).
    Kept for existing callers; prefer openrouter_payment_error_message() below
    in new code, since it also catches the "actually out of credits" 402."""
    status_code = getattr(e, "status_code", None)
    return status_code == 402 and "in_flight_budget_exhausted" in str(e)


def openrouter_payment_error_message(e: Exception) -> Optional[str]:
    """Returns a clear, actionable message for either of OpenRouter's 402
    payment errors, or None if `e` is something else. Both are permanent for
    the current request - retrying immediately (a retry loop's default
    behavior for any exception) just burns the user's wait time on a
    guaranteed-identical failure, so every AI call site's retry loop should
    check this in its except block and raise the message immediately instead
    of looping again:

      - 'in_flight_budget_exhausted': a transient per-account concurrency
        ceiling. Clears on its own in a couple of minutes.
      - 'openrouter_credits' / 'requires more credits': the account's actual
        balance can't cover this request. Needs credits added, a smaller
        max_tokens, or a free model - won't resolve by waiting.
    """
    if getattr(e, "status_code", None) != 402:
        return None
    text = str(e)
    if "in_flight_budget_exhausted" in text:
        return BUDGET_EXHAUSTED_MESSAGE
    if "openrouter_credits" in text or "requires more credits" in text:
        return INSUFFICIENT_CREDITS_MESSAGE
    return None
