"""In-process, per-worker TTL cache for read-heavy endpoints (dashboard listings,
analytics) - deliberately NOT Redis (app/core/cache.py's RedisCache), since Redis
isn't actually running in this deployment ("Redis unavailable ... caching
disabled" at startup) and a dashboard load shouldn't depend on a separate
service just to feel fast. A short TTL (seconds, not minutes) is the point: it
absorbs a burst of near-simultaneous requests for the same data (e.g. a
dashboard's several widgets each asking for the same course's analytics) without
serving noticeably stale data.

Not safe across multiple worker processes (each has its own cache) - fine for
this app's current single-process deployment; would need Redis for a
multi-worker one.
"""
import time
from typing import Any, Callable

# key -> (expiry time on the monotonic clock, cached value)
_store: dict[str, tuple[float, Any]] = {}


def get_or_compute(key: str, ttl_seconds: float, compute: Callable[[], Any]) -> Any:
    """Return the cached value for `key` if it has not expired; otherwise call
    `compute()`, cache the result for `ttl_seconds`, and return it."""
    cached = _store.get(key)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    # Second tier (only when Redis is close enough to be quicker than recomputing): shared by every worker, survives restarts.
    from app.core.cache import cache
    shared = cache.get_json(f"sc:{key}") if cache.page_cache else None
    if shared is not None:
        _store[key] = (time.monotonic() + ttl_seconds, shared)
        return shared
    value = compute()
    _store[key] = (time.monotonic() + ttl_seconds, value)
    if cache.page_cache:
        try:
            cache.set_json(f"sc:{key}", value, ttl_seconds=max(1, int(ttl_seconds)))
        except Exception:  # a value Redis cannot hold (not plain JSON) just stays in memory
            pass
    return value

