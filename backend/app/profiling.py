"""Opt-in per-request profiling: PROFILE_REQUESTS=true adds `X-DB-Queries` and `Server-Timing`
headers (database query count/time and total time) to every response.

Why it exists: the database is remote (~70 ms per round trip), so a slow endpoint is almost always
"too many queries", not slow Python. These headers make an N+1 visible straight from the browser's
network tab instead of guessing. Off by default so production responses carry no internals.
"""
import contextvars
import time

from sqlalchemy import event

from app.config import settings
from app.database.connection import engine

_stats: contextvars.ContextVar = contextvars.ContextVar("request_db_stats", default=None)


def install(app) -> None:
    if not settings.PROFILE_REQUESTS:
        return

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):
        s = _stats.get()
        if s is not None:
            context._qstart = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _after(conn, cursor, statement, parameters, context, executemany):
        s = _stats.get()
        if s is not None:
            s["n"] += 1
            s["ms"] += (time.perf_counter() - getattr(context, "_qstart", time.perf_counter())) * 1000

    @app.middleware("http")
    async def _profile(request, call_next):
        s = {"n": 0, "ms": 0.0}
        _stats.set(s)
        t0 = time.perf_counter()
        response = await call_next(request)
        total = (time.perf_counter() - t0) * 1000
        response.headers["X-DB-Queries"] = str(s["n"])
        response.headers["Server-Timing"] = f"db;dur={s['ms']:.0f}, total;dur={total:.0f}"
        response.headers["Access-Control-Expose-Headers"] = "X-DB-Queries, Server-Timing"
        return response
