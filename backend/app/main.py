# Application entry point: builds the FastAPI app, runs startup seeding, configures CORS and mounts every router.
import os
import uvicorn
import logging
import threading
import time
from sqlalchemy.exc import OperationalError, TimeoutError as SATimeoutError
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from app.config import settings
from app.database.connection import engine
from app.database import models

# Import routers
from app.auth.routes import router as auth_router, _prewarm_google_certs_cache
from app.courses.routes import router as courses_router
from app.enrollment.routes import router as enrollment_router
from app.upload.routes import router as upload_router
from app.knowledge_graph.routes import router as graph_router
from app.notifications.routes import router as notifications_router
from app.announcements.routes import router as announcements_router
from app.assignments.routes import router as assignments_router
from app.programs.routes import router as programs_router
from app.materials.routes import router as materials_router
from app.meetings.routes import router as meetings_router
from app.stream.routes import router as stream_router
from app.students.routes import router as students_router
from app.notification_preferences.routes import router as notification_preferences_router
from app.assistant.routes import router as assistant_router
from app.calendar.routes import router as calendar_router
from app.contact.routes import router as contact_router
from app.comments.routes import router as comments_router
from app.analytics.routes import router as analytics_router
from app.model_eval.routes import router as model_eval_router
from app.content_processing.routes import router as content_processing_router
from app.schedule.routes import router as schedule_router
from app.curriculum.routes import router as curriculum_router
from app.mastery.routes import router as mastery_router
from app.content_generation.routes import router as content_generation_router
from app.gamification.routes import router as gamification_router, catalog_router as gamification_catalog_router
from app.gamification.game_routes import router as games_router
from app.study.routes import router as study_router
from app.question_bank.routes import router as question_bank_router
from app.exams.routes import router as exams_router
from app.practice.routes import router as practice_router
from app.live.routes import router as live_router
from app.adaptive_engine.routes import router as adaptive_engine_router
from app.outcomes.routes import router as outcomes_router
from app.outcomes.change_requests import router as outcome_changes_router
from app.automation.routes import router as automation_router

logger = logging.getLogger("conceptintel")

# Sentry - error/crash monitoring. No-op if SENTRY_DSN isn't set (same pattern as
# every other optional integration in this codebase).
if settings.SENTRY_DSN:
    import sentry_sdk
    def _drop_client_noise(event, hint):
        """Drops events that are not bugs: a browser that closes or cancels a request
        (ClientDisconnected / CancelledError) - frequent here because pages poll - would
        otherwise bury the real errors in the Sentry issue list."""
        exc_info = hint.get("exc_info")
        if exc_info and exc_info[0].__name__ in ("ClientDisconnect", "ClientDisconnected", "CancelledError"):
            return None
        # Telemetry that failed to ship is not an app bug: a slow link to Langfuse's cloud must not page us.
        if (event.get("logger") or "").startswith(("opentelemetry", "langfuse")):
            return None
        return event

    sentry_sdk.init(
        dsn=settings.SENTRY_DSN, traces_sample_rate=0.2, send_default_pii=False,
        before_send=_drop_client_noise,
    )
    logger.info("Sentry error monitoring enabled.")
else:
    logger.info("SENTRY_DSN not set - Sentry error monitoring disabled.")

if settings.JWT_SECRET_WAS_GENERATED:
    logger.error(
        "JWT_SECRET is not set - a random secret was generated for this process "
        "only. Every existing login session will be invalidated the next time this "
        "process restarts (deploy, crash, reload), forcing everyone to sign in "
        "again. Set a real JWT_SECRET in production so sessions survive restarts."
    )

if not (settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY and settings.AWS_S3_BUCKET) \
        and not (settings.SUPABASE_URL and settings.SUPABASE_KEY):
    logger.warning(
        "No S3 or Supabase storage configured - uploaded files (course materials, "
        "assignment attachments/submissions) will be written to local disk. On "
        "Render's free tier this disk is ephemeral and is wiped on every restart "
        "or redeploy. Set SUPABASE_URL+SUPABASE_KEY (or AWS_*) before going live."
    )

# FAST PATH: the schema work below costs one database round trip per table/column/index. Against a
# remote database (~1s each) that is several MINUTES of boot during which the API looks dead, and
# every auto-reload repeats it. A one-row stamp (hash of the model tables+columns plus the revision
# below) lets an up-to-date database skip all of it with a single query. Bump
# _STARTUP_SCHEMA_REV whenever you add a hand-written ALTER to the block below.
_STARTUP_SCHEMA_REV = "2026-12-09-a"


class _SchemaUpToDate(Exception):
    """Control flow only: the stored stamp matches, skip the slow schema block."""


def _schema_signature() -> str:
    import hashlib
    parts = [_STARTUP_SCHEMA_REV]
    for t in sorted(models.Base.metadata.tables.values(), key=lambda x: x.name):
        parts.append(t.name + ":" + ",".join(sorted(c.name for c in t.columns)))
        parts.append(",".join(sorted(i.name or "" for i in t.indexes)))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


def _stored_schema_signature():
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT sig FROM conceptintel_schema_stamp LIMIT 1")).first()
            return row[0] if row else None
    except Exception:  # noqa: BLE001 - table missing on first run
        return None


def _write_schema_signature(sig: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS conceptintel_schema_stamp (sig VARCHAR(64) NOT NULL)"))
        conn.execute(text("DELETE FROM conceptintel_schema_stamp"))
        conn.execute(text("INSERT INTO conceptintel_schema_stamp (sig) VALUES (:s)"), {"s": sig})


# Startup step 1: create the PostgreSQL tables (and pgvector extension) if missing
# Wrapped in try-except so app can still boot even if DB is temporarily unavailable
_SIG = _schema_signature()
try:
    if _stored_schema_signature() == _SIG:
        raise _SchemaUpToDate()
    # ContentChunk.embedding is a pgvector column - the `vector` type must exist in
    # this Postgres database before create_all() can create that table. Supabase
    # ships the extension but it must be enabled per-project; this makes that
    # explicit/automatic rather than requiring a separate manual dashboard step.
    with engine.connect() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        conn.commit()
    models.Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        # A chapter can now be mapped onto several ranges of one book (see curriculum/book_chapters.py).
        conn.execute(text("ALTER TABLE file_chapter_segments DROP CONSTRAINT IF EXISTS uq_file_chapter"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_file_chapter ON file_chapter_segments (file_id, chapter_id)"))
    # create_all() cannot add columns to an existing table, so the similar-assignment /
    # misconception columns are ensured here too (idempotent; same as
    # scripts/add_similarity_misconception_columns.py) - otherwise an existing database
    # would error on every submission query until that script was run by hand.
    with engine.begin() as conn:
        # The grade review gate columns (scripts/add_rubric_levels_and_grade_review.py)
        # are ensured here too: a database that missed that script made every query on
        # assignment_submissions fail with "column grade_status does not exist".
        _had_grade_status = conn.execute(text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'assignment_submissions' AND column_name = 'grade_status'"
        )).first() is not None
        conn.execute(text(
            "ALTER TABLE assignment_submissions "
            "ADD COLUMN IF NOT EXISTS grade_status VARCHAR NOT NULL DEFAULT 'Ungraded'"
        ))
        conn.execute(text("ALTER TABLE assignment_submissions ADD COLUMN IF NOT EXISTS grading_locked_at TIMESTAMP"))
        if not _had_grade_status:
            # Submissions graded before the review gate existed were already visible to
            # students, so they are Approved (not hidden as PendingReview) - one time only.
            conn.execute(text(
                "UPDATE assignment_submissions SET grade_status = 'Approved' "
                "WHERE grade IS NOT NULL AND grade_status = 'Ungraded'"
            ))
        # Exam availability window (calendar + reminders); same idempotent pattern.
        conn.execute(text("ALTER TABLE exams ADD COLUMN IF NOT EXISTS opens_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE exams ADD COLUMN IF NOT EXISTS closes_at TIMESTAMP"))
        for _col in ("extracted_text", "similarity_json", "misconceptions_json", "text_body", "viva_json"):
            conn.execute(text(f"ALTER TABLE assignment_submissions ADD COLUMN IF NOT EXISTS {_col} TEXT"))
        # Typed-text submissions have no file, so the file columns must accept NULL
        # (idempotent: dropping NOT NULL on an already-nullable column is a no-op).
        conn.execute(text("ALTER TABLE assignment_submissions ALTER COLUMN file_url DROP NOT NULL"))
        conn.execute(text("ALTER TABLE assignment_submissions ALTER COLUMN file_filename DROP NOT NULL"))
    # create_all() also never adds indexes to a table that already exists, so an
    # existing database would keep running foreign-key lookups (enrollments by
    # student/course, courses by teacher, ...) as full table scans. One query lists
    # the indexes that exist; only the missing ones are created (idempotent, and a
    # no-op after the first boot).
    with engine.connect() as conn:
        _existing_indexes = {row[0] for row in conn.execute(text(
            "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()"
        ))}
    for _table in models.Base.metadata.tables.values():
        for _index in _table.indexes:
            if _index.name and _index.name not in _existing_indexes:
                _index.create(bind=engine, checkfirst=True)
                logger.info(f"Created missing index {_index.name}")
    _write_schema_signature(_SIG)
    logger.info("Database tables created/verified successfully.")
except _SchemaUpToDate:
    logger.info("Database schema stamp matches - skipped table/index checks.")
except Exception as e:
    logger.error(f"WARNING: Could not create database tables: {e}")
    logger.error("Ensure PostgreSQL is running and DATABASE_URL in .env is correct.")


def _close_interrupted_runs() -> None:
    """Runs on every start (not only when the schema changed)."""
    try:
        with engine.begin() as conn:
            # Concept-structuring runs live in this process. If the server stopped mid-run the job
            # row stays "in progress" forever (UI spins, a new run is refused with 409). Runs of
            # that kind untouched for 10+ minutes cannot still be alive, so they are closed as
            # Failed. The Awaiting* statuses are human review gates and are left alone.
            conn.execute(text(
                "UPDATE graph_build_jobs SET status = 'Failed', "
                "error_message = 'Interrupted: the server stopped while this run was in progress. Start it again.', "
                "updated_at = NOW() "
                "WHERE status IN ('Queued','ExtractingText','CleaningAndStructuring','Diffing') "
                "AND updated_at < NOW() - INTERVAL '10 minutes'"
            ))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not close interrupted runs: {e}")


_close_interrupted_runs()


def seed_course_catalog():
    """Idempotently seed the predefined course catalog (only 3 offerings are ever
    selectable when creating a course instance). Only inserts if the table is empty.

    PF -> OOP -> (independent) Calculus: Programming Fundamentals is the
    prerequisite for Object-Oriented Programming (you cannot design classes
    before you can write a function), and Calculus stands on its own as the
    third subject - matching a first-year CS semester line-up. A full demo
    concept graph + CLO/PLO/GA structure for these three lives in
    scripts/seed_pf_oop_calculus_demo.py, run separately since it needs a live
    Neo4j connection this startup-time seed does not require."""
    from app.database.connection import SessionLocal
    from app.database.models import CourseCatalog

    db = SessionLocal()
    try:
        if db.query(CourseCatalog).count() > 0:
            return

        pf = CourseCatalog(name="Programming Fundamentals", code="PF101")
        db.add(pf)
        db.flush()

        # Object-Oriented Programming requires Programming Fundamentals as a prerequisite.
        oop = CourseCatalog(name="Object-Oriented Programming", code="OOP201", prerequisite_catalog_id=pf.id)
        db.add(oop)
        db.flush()

        calculus = CourseCatalog(name="Calculus", code="MTH101")
        db.add(calculus)
        db.flush()

        db.commit()
        logger.info("Seeded predefined course catalog (Programming Fundamentals, Object-Oriented Programming, Calculus).")
    except Exception as e:
        logger.error(f"WARNING: Could not seed course catalog: {e}")
        db.rollback()
    finally:
        db.close()


# Startup step 2: seed the predefined course catalog
try:
    seed_course_catalog()
except Exception as e:
    logger.error(f"WARNING: Course catalog seeding failed: {e}")

# Startup step 3: seed the gamification badge catalog
try:
    from app.database.connection import SessionLocal as _SessionLocal
    from app.gamification.seed import seed_badges
    _db = _SessionLocal()
    try:
        seed_badges(_db)
        logger.info("Seeded/verified gamification badge catalog.")
    finally:
        _db.close()
except Exception as e:
    logger.error(f"WARNING: Badge catalog seeding failed: {e}")

# The FastAPI application object; uvicorn serves this as app.main:app
app = FastAPI(
    title="ConceptIntel API",
    description="Concept Graph-Based Concept Intelligence Platform — Air University, Islamabad",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc"
)


DB_DOWN_MESSAGE = ("The database can't be reached right now. This is usually an internet connection problem - "
                   "check your connection and try again in a moment. Nothing was lost.")


@app.exception_handler(OperationalError)
@app.exception_handler(SATimeoutError)
async def database_unreachable_handler(request: Request, exc: Exception):
    """No internet / database paused: answer 503 with a plain message (the frontend shows its connection banner for
    503) instead of the generic 500 "something went wrong" that looks like a bug in the app."""
    logger.warning("Database unreachable on %s %s: %s", request.method, request.url.path, str(exc)[:160])
    return JSONResponse(status_code=503, content={"detail": DB_DOWN_MESSAGE})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Last line of defence: any bug that escapes a route becomes a readable JSON error
    (instead of a bare 500 the browser reports as a network failure) and is logged with
    its traceback. The server keeps running either way."""
    import uuid
    # The browser closed the connection (navigated away / cancelled a request) while we were
    # replying. Nothing is broken and nobody is listening - don't log a scary traceback.
    if type(exc).__name__ in ("ClientDisconnected", "ClosedResourceError", "BrokenResourceError", "EndOfStream"):
        logger.debug("Client disconnected during %s %s", request.method, request.url.path)
        return JSONResponse(status_code=499, content={"detail": "Client closed the request."})
    ref = uuid.uuid4().hex[:8]
    logger.exception("Unhandled error [%s] on %s %s", ref, request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": f"Something went wrong on the server while handling this request. Please try again; if it keeps happening, quote reference {ref}."},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    # Custom 422 handler: flattens Pydantic errors into one readable string (details below).
    """FastAPI's default 422 response shape for a body/query validation failure is
    `{"detail": [{"type", "loc", "msg", "input", "ctx", "url"}, ...]}` - a list of
    structured error OBJECTS, not the plain string every other error response in
    this app uses (every `raise HTTPException(detail="...")` sends a string).
    Every frontend screen that does `setError(err.response?.data?.detail || '...')`
    assumes it's always a string and renders it directly as text - confirmed live:
    an email that fails validate_deliverable_email (or any other field_validator
    ValueError, or simply a missing/malformed field) crashed the whole page with
    "Objects are not valid as a React child" and a blank white screen, no error
    shown to the user at all. Reformatting here, once, fixes it for every endpoint
    and every existing/future frontend call site - not just the one that was hit."""
    messages = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", []) if p != "body")
        msg = err.get("msg", "Invalid value")
        messages.append(f"{loc}: {msg}" if loc else msg)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": "; ".join(messages) or "Invalid request."},
    )

# Any successful write moves the change counter (app/core/change_feed.py) so open browsers refresh themselves.
@app.middleware("http")
async def _bump_change_feed(request, call_next):
    response = await call_next(request)
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and response.status_code < 400 and "/sync/" not in request.url.path:
        from app.core import change_feed
        change_feed.bump()
    return response

# Compress JSON responses over 1 KB (dashboards and lists shrink ~5-10x, which is
# most of the perceived wait on a slow connection). Added before CORS so CORS
# headers are applied to the compressed response too.
app.add_middleware(GZipMiddleware, minimum_size=1000)

# Enable CORS for frontend API calls - origins come from ALLOWED_ORIGINS (comma-
# separated), defaulting to the local Vite dev server. Auth here is a Bearer
# token, not cookies, so this deliberately does not mix allow_credentials with a
# wildcard origin (CORS's browsers reject that combination anyway).
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.ALLOWED_ORIGINS.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from app.profiling import install as _install_profiling
_install_profiling(app)  # no-op unless PROFILE_REQUESTS=true

# Register all feature routers; each module owns its own URL paths, all mounted under /api
app.include_router(auth_router, prefix="/api")
app.include_router(courses_router, prefix="/api")
app.include_router(enrollment_router, prefix="/api")
app.include_router(upload_router, prefix="/api")
app.include_router(graph_router, prefix="/api")
app.include_router(notifications_router, prefix="/api")
app.include_router(announcements_router, prefix="/api")
app.include_router(assignments_router, prefix="/api")
app.include_router(programs_router, prefix="/api")
app.include_router(materials_router, prefix="/api")
app.include_router(meetings_router, prefix="/api")
app.include_router(stream_router, prefix="/api")
app.include_router(students_router, prefix="/api")
app.include_router(notification_preferences_router, prefix="/api")
app.include_router(assistant_router, prefix="/api")
app.include_router(calendar_router, prefix="/api")
app.include_router(contact_router, prefix="/api")
app.include_router(comments_router, prefix="/api")
app.include_router(analytics_router, prefix="/api")
app.include_router(model_eval_router, prefix="/api")
app.include_router(content_processing_router, prefix="/api")
app.include_router(schedule_router, prefix="/api")
app.include_router(curriculum_router, prefix="/api")
app.include_router(mastery_router, prefix="/api")
app.include_router(content_generation_router, prefix="/api")
app.include_router(gamification_router, prefix="/api")
app.include_router(gamification_catalog_router, prefix="/api")
app.include_router(games_router, prefix="/api")
app.include_router(study_router, prefix="/api")
app.include_router(question_bank_router, prefix="/api")
app.include_router(exams_router, prefix="/api")
app.include_router(practice_router, prefix="/api")
app.include_router(live_router, prefix="/api")
app.include_router(adaptive_engine_router, prefix="/api")
from app.core.change_feed import router as change_feed_router
from app.rubric_templates.routes import router as rubric_templates_router
app.include_router(change_feed_router, prefix="/api")
app.include_router(rubric_templates_router, prefix="/api")
app.include_router(outcomes_router, prefix="/api")
app.include_router(outcome_changes_router, prefix="/api")
app.include_router(automation_router, prefix="/api")


def _keep_db_pool_warm():
    """Pings the database on a fixed interval so pooled connections never sit idle
    long enough for the hosted Postgres's own connection pooler (Supabase) to drop
    them server-side. Without this, the connection warmed once at startup (above)
    goes stale during any real gap between requests - a user reading a page,
    completing Google's OAuth popup, simply pausing - and pool_pre_ping then pays a
    full reconnect (observed ~2.7s) synchronously on THAT request. That is what
    made sign-in (and any other "first request after a pause") feel randomly slow:
    not the request itself, but a cold reconnect hidden inside it. A cheap
    heartbeat well under any idle-connection timeout keeps the pool warm instead.

    The first ping used to happen only after the initial `time.sleep(40)` below -
    which meant every dev-server restart (very frequent with --reload) left a
    ~40s window, right after boot, where the pool was still genuinely cold. A
    user signing in during that window (extremely likely right after any code
    change - it is exactly when a developer re-tests) paid the full reconnect
    cost on their real request instead of on this background thread. Pinging
    once immediately, before entering the wait loop, closes that window."""
    _warm_db_connections()
    while True:
        time.sleep(40)
        _warm_db_connections()


# How many pooled connections to keep warm. A page fires several requests at once (course details, files,
# roster, jobs...), and each needs its OWN connection: warming a single one left every other request paying a
# fresh ~2.5s connect to the remote database.
DB_WARM_CONNECTIONS = int(os.getenv("DB_WARM_CONNECTIONS", "6"))


def _warm_db_connections(n: int = DB_WARM_CONNECTIONS) -> None:
    """Open and ping n connections at the same time (holding them together so the pool really creates n,
    instead of reusing one), then hand them back. Also refreshes any that pool_recycle expired, here in the
    background rather than inside a user's request."""
    barrier = threading.Barrier(n, timeout=20)

    def one() -> None:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
        except Exception as e:
            logger.warning(f"DB keep-alive ping failed: {e}")
            try:
                barrier.abort()
            except Exception:
                pass

    threads = [threading.Thread(target=one, daemon=True) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)


@app.on_event("startup")
def _start_db_keepalive() -> None:
    """Startup hook: launch the DB keep-alive and Google-certs prewarm in background daemon threads."""
    threading.Thread(target=_keep_db_pool_warm, daemon=True).start()
    # Same cold-start problem, different resource: see _prewarm_google_certs_cache's
    # own docstring (app/auth/routes.py) for why this also needs to happen at boot
    # rather than on the first real Google sign-in.
    threading.Thread(target=_prewarm_google_certs_cache, daemon=True).start()
    threading.Thread(target=_prewarm_local_embedding_model, daemon=True).start()
    threading.Thread(target=_prewarm_concept_graphs, daemon=True).start()
    # Daily teacher-automation job (idempotent, advisory-locked; see app/automation/scheduler.py).
    from app.automation import scheduler as _automation_scheduler
    _automation_scheduler.start()
    # Upcoming-event reminders (24h / 1h). start_reminder_loop guards against a second
    # start in the same process; the DB unique key guards against other processes.
    from app.notifications.reminders import start_reminder_loop
    start_reminder_loop()


def _prewarm_concept_graphs() -> None:
    """Fetch each course catalog's concept graph once at boot (hosted Neo4j takes 2-10s) so the
    first student concept map / teacher heatmap after a restart is served from cache."""
    try:
        from app.database.connection import SessionLocal
        from app.database.models import Course
        from app.adaptive_engine.routes import _fetch_graph
        db = SessionLocal()
        try:
            ids = {cid for (cid,) in db.query(Course.catalog_id).filter(Course.catalog_id.isnot(None)).distinct().all()}
        finally:
            db.close()
        for cid in ids:
            try:
                _fetch_graph(cid)
            except Exception as e:  # noqa: BLE001
                logger.warning("Graph prewarm failed for catalog %s: %s", cid, e)
    except Exception as e:  # noqa: BLE001
        logger.warning("Graph prewarm skipped: %s", e)


def _prewarm_local_embedding_model() -> None:
    """Load the local embedding model at boot. Its first use downloads/loads the
    model, which takes longer than the frontend's request timeout - so without this
    the first Content Search after every restart is cancelled before it returns."""
    try:
        from app.rag import embeddings
        if embeddings._is_local():
            embeddings._get_local_model()
    except Exception as e:
        logger.warning(f"Embedding model prewarm failed: {e}")


@app.get("/")
def read_root():
    """Root endpoint: basic API info, handy as a smoke test."""
    return {
        "name": "ConceptIntel API",
        "status": "healthy",
        "version": "1.0.0",
        "description": "AI-powered Concept Graph Concept Intelligence Platform",
        "docs": "/docs"
    }


@app.get("/health")
def health_check():
    """Quick health-check endpoint for monitoring."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_status = "connected"
    except Exception:
        db_status = "disconnected"
    return {"status": "ok", "database": db_status}


if __name__ == "__main__":
    # Render (and most PaaS hosts) inject the port to bind via $PORT rather than
    # letting the app choose one - falls back to 8000 for local `python app/main.py`.
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=True)
