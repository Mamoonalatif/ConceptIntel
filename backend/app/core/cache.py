# Redis cache wrapper with graceful fallback when Redis is unavailable.
import hashlib
import json
import logging
from typing import Any, Optional

import redis

from app.config import settings

logger = logging.getLogger("conceptintel.cache")


class RedisCache:
    """Thin wrapper around a Redis client. Degrades to a no-op cache (every get()
    misses, every set() is ignored) if Redis isn't reachable, so the app keeps
    working exactly as before Redis was introduced - just without the speedup/
    cost-savings until Redis is actually running."""

    def __init__(self):
        """Connect to Redis in a background thread. The app does NOT wait for it: a remote Redis can
        take 20s+ to answer the first ping, which used to hold up every server start. Until the ping
        succeeds client stays None and the cache behaves as a no-op (every get misses)."""
        import threading
        self.client: Optional[redis.Redis] = None
        self.rtt_ms: Optional[float] = None
        self.page_cache = False  # set once connected: see REDIS_PAGE_CACHE
        threading.Thread(target=self._connect, daemon=True).start()

    def _connect(self) -> None:
        try:
            client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
            client.ping()
            import time
            samples = []
            for _ in range(3):
                t = time.perf_counter()
                client.get("ci:probe")
                samples.append((time.perf_counter() - t) * 1000)
            self.rtt_ms = sorted(samples)[1]
            mode = settings.REDIS_PAGE_CACHE
            self.page_cache = mode == "on" or (mode == "auto" and self.rtt_ms < 60)
            self.client = client
            logger.info("Connected to Redis (%.0f ms per call). Page-data caching in Redis: %s.", self.rtt_ms,
                        "ON" if self.page_cache else "off (Redis is slower than the database from here; set REDIS_PAGE_CACHE=on to force)")
        except Exception as e:
            logger.warning("Redis unavailable (%s) - caching disabled, running without it.", str(e))
            self.client = None

    def get_json(self, key: str) -> Optional[Any]:
        """Return the cached JSON value for `key`, or None on miss/error/no Redis."""
        if not self.client:
            return None
        try:
            raw = self.client.get(key)
            return json.loads(raw) if raw else None
        except Exception as e:
            logger.warning("Redis GET failed for key %s: %s", key, str(e))
            return None

    def set_json(self, key: str, value: Any, ttl_seconds: Optional[int] = None) -> None:
        """Store `value` as JSON under `key` with an expiry (default from settings)."""
        if not self.client:
            return
        try:
            self.client.set(key, json.dumps(value), ex=ttl_seconds or settings.REDIS_CACHE_TTL_SECONDS)
        except Exception as e:
            logger.warning("Redis SET failed for key %s: %s", key, str(e))

    def delete_prefix(self, prefix: str) -> None:
        """Best-effort delete of every key starting with `prefix`, off the caller's thread (a remote Redis is slow)."""
        if not self.client or not self.page_cache:
            return
        import threading

        def run():
            try:
                for k in self.client.scan_iter(match=f"{prefix}*", count=200):
                    self.client.delete(k)
            except Exception as e:
                logger.warning("Redis delete of %s* failed: %s", prefix, str(e))
        threading.Thread(target=run, daemon=True).start()


def content_hash(*parts: str) -> str:
    """Stable hash of one or more text parts, used as a cache key so identical
    (text, teacher_notes) pairs skip a repeat generation API call."""
    h = hashlib.sha256()
    for part in parts:
        h.update((part or "").encode("utf-8", errors="ignore"))
        h.update(b"\x00")
    return h.hexdigest()


# Shared singleton used by the rest of the app (and by rate_limit.py).
cache = RedisCache()
