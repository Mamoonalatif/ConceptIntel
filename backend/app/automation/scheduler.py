"""In-process daily scheduler for the teacher-automation job.

A small daemon thread (no extra dependency) that wakes every minute and runs the job once
per calendar day at/after AUTOMATION_RUN_HOUR (local time, default 6). Guards:
  * uvicorn --reload: the reloader parent never imports the app, only the worker does, and
    the thread is a daemon so it dies with the worker.
  * multiple workers/instances: a Postgres session-level advisory lock means only one process
    runs the job at a time; the job is also idempotent (existing items are skipped), so a
    missed lock can never create duplicates.
Set AUTOMATION_ENABLED=false to disable. If the server was down at the run hour, the first
tick after startup performs the missed run (catch-up).
"""
import logging
import os
import threading
import time
from datetime import date, datetime
from typing import Optional

from sqlalchemy import text

from app.database.connection import SessionLocal, engine

logger = logging.getLogger("conceptintel.automation.scheduler")

_LOCK_KEY = 7421903  # arbitrary app-wide advisory-lock id
_started = False
_start_guard = threading.Lock()
_last_run_date: Optional[date] = None


def _run_hour() -> int:
    try:
        return max(0, min(23, int(os.getenv("AUTOMATION_RUN_HOUR", "6"))))
    except ValueError:
        return 6


def run_once() -> Optional[dict]:
    """Runs the daily job under the advisory lock. Returns per-course results, or None if another process holds the lock."""
    from app.automation.service import run_daily_job

    conn = None
    try:
        if engine.dialect.name == "postgresql":
            conn = engine.connect()
            if not conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _LOCK_KEY}).scalar():
                logger.info("Automation job already running in another process; skipping.")
                return None
        db = SessionLocal()
        try:
            results = run_daily_job(db)
        finally:
            db.close()
        created = sum(len(r.get("created", [])) for r in results.values())
        logger.info("Automation job finished: %d course(s), %d item(s) created.", len(results), created)
        return results
    finally:
        if conn is not None:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _LOCK_KEY})
            finally:
                conn.close()


def _loop() -> None:
    global _last_run_date
    time.sleep(30)  # let startup finish first
    while True:
        try:
            now = datetime.now()
            if now.hour >= _run_hour() and _last_run_date != now.date():
                _last_run_date = now.date()
                run_once()
        except Exception:  # noqa: BLE001 - the loop must survive any failure
            logger.exception("Automation scheduler tick failed")
        time.sleep(60)


def start() -> None:
    """Starts the scheduler thread once per process (no-op if disabled or already started)."""
    global _started
    if os.getenv("AUTOMATION_ENABLED", "true").lower() in ("0", "false", "no"):
        logger.info("Teacher automation scheduler disabled (AUTOMATION_ENABLED=false).")
        return
    with _start_guard:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, name="automation-scheduler", daemon=True).start()
    logger.info("Teacher automation scheduler started (daily at %02d:00 local).", _run_hour())
