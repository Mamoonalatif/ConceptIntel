# Database engine, session factory and the get_db dependency used by every route.
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base
from app.config import settings

# Create engine
# pool_size=5/max_overflow=10 (SQLAlchemy's defaults, previously left unset here)
# cap this process at 15 concurrent DB connections - confirmed live: "QueuePool
# limit of size 5 overflow 10 reached, connection timed out". A single page like
# course details now fires 3-4 concurrent requests on its own (see
# frontend/src/pages/CourseDetail.tsx's Promise.all), the sidebar/notifications
# poll independently, and DATABASE_URL already points at Supabase's own pooler
# (pgbouncer) - which is designed to multiplex far more than 15 connections.
# Raising the ceiling here doesn't fix a slow network, but it stops ordinary
# concurrent page loads from exhausting the pool and timing out real requests.
engine = create_engine(
    settings.DATABASE_URL,
    # No blanket pre-ping: against the remote Supabase pooler every round trip is ~0.3-1s, and a ping
    # on EVERY checkout was a third of each request's cost. The idle-only ping below replaces it.
    pool_pre_ping=False,
    pool_recycle=240,
    pool_size=15,
    max_overflow=15,
    # How long a request waits for a pool slot before giving up - the default
    # (30s) is what turned pool exhaustion into a request hanging for 30s and
    # then failing outright, instead of failing fast with a clear error.
    pool_timeout=10,
)

# Ping a pooled connection only if it sat idle for a while (it may have been dropped by the pooler).
# Hot connections - reused within seconds - skip the extra round trip entirely.
import time as _time
from sqlalchemy import event as _event, exc as _exc

IDLE_PING_AFTER_SECONDS = 30


@_event.listens_for(engine, "checkin")
def _stamp_last_used(dbapi_conn, record):
    record.info["last_used"] = _time.monotonic()


@_event.listens_for(engine, "checkout")
def _ping_if_idle(dbapi_conn, record, proxy):
    last = record.info.get("last_used")
    if last is None or _time.monotonic() - last < IDLE_PING_AFTER_SECONDS:
        return
    cur = dbapi_conn.cursor()
    try:
        cur.execute("SELECT 1")
    except Exception as exc:  # dropped while idle: make the pool discard it and reconnect
        raise _exc.DisconnectionError() from exc
    finally:
        cur.close()


# Session factory (each request gets its own session; commits are explicit)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Declarative base: every ORM model in models.py inherits from this
Base = declarative_base()

def get_db():
    """FastAPI dependency to yield database sessions."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
