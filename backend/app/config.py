# Central application settings loaded from environment variables (.env).
import os
import secrets
from pathlib import Path
from dotenv import load_dotenv


# Load environment variables from .env file
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=BASE_DIR / ".env")

class Settings:
    """All configuration, read once from environment variables / .env at import time.
    Every attribute has a safe default so the app can start with optional services
    (email, Redis, Langfuse, S3...) left unconfigured."""
    # Postgres Configuration - hosted on Supabase (Project Settings -> Database ->
    # Connection string, Session/Transaction pooler URI). No local Postgres install
    # is part of this project anymore - DATABASE_URL must be set in .env.
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")

    # JWT Authentication
    # No JWT_SECRET in the environment used to silently fall back to a fixed,
    # hardcoded string baked into this file - every deployment left unconfigured
    # shared the exact same signing key, so anyone could forge a valid auth token
    # for ANY user against ANY such deployment (this repo's git history, or the
    # public source itself, was the key). A per-process random secret closes that:
    # it can't be known in advance and isn't shared across deployments, at the cost
    # of invalidating every session on restart if JWT_SECRET is never actually set -
    # a real availability annoyance, but never a forgeable-token vulnerability. See
    # app/main.py for the startup warning this drives.
    _env_jwt_secret = os.getenv("JWT_SECRET", "")
    JWT_SECRET_WAS_GENERATED: bool = not _env_jwt_secret
    JWT_SECRET: str = _env_jwt_secret or secrets.token_urlsafe(48)
    JWT_ALGORITHM: str = os.getenv("JWT_ALGORITHM", "HS256")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"))
    # A long-lived companion to the access token, issued alongside it at login and
    # exchanged for a fresh access token via POST /auth/refresh - lets a session
    # outlive ACCESS_TOKEN_EXPIRE_MINUTES without forcing a full re-login.
    REFRESH_TOKEN_EXPIRE_DAYS: int = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "30"))

    # Google Sign-In (OAuth 2.0 client ID from Google Cloud Console, "Web application" type)
    GOOGLE_CLIENT_ID: str = os.getenv("GOOGLE_CLIENT_ID", "")
    # Optional: Google Programmable Search (free ~100 searches/day) for the assignment web-copy check. Off when unset.
    GOOGLE_SEARCH_API_KEY: str = os.getenv("GOOGLE_SEARCH_API_KEY", "")
    GOOGLE_SEARCH_CX: str = os.getenv("GOOGLE_SEARCH_CX", "")
    # Alternative to Google (which no longer gives new projects the Custom Search API): serper.dev, free signup, searches the whole web.
    SERPER_API_KEY: str = os.getenv("SERPER_API_KEY", "")

    # Public URL of the deployed frontend (e.g. https://conceptintel.vercel.app, no
    # trailing slash needed) - used to build links in outbound emails/notifications
    # (password reset, grade notifications). Defaults to the local Vite dev server.
    FRONTEND_URL: str = os.getenv("FRONTEND_URL", "http://localhost:5173")

    # Comma-separated list of origins allowed to call this API (e.g.
    # "https://conceptintel.vercel.app,https://www.mydomain.com"). Defaults cover
    # local dev only - set this in production instead of relying on "*".
    ALLOWED_ORIGINS: str = os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://localhost:3000,http://127.0.0.1:5173,http://127.0.0.1:3000")

    # Outbound email (Gmail SMTP with an App Password - free, no third-party signup).
    # Leave unset to skip email delivery; credentials are still shown in the API
    # response either way, so nothing breaks if this isn't configured.
    SMTP_EMAIL: str = os.getenv("SMTP_EMAIL", "")
    SMTP_APP_PASSWORD: str = os.getenv("SMTP_APP_PASSWORD", "")
    # Display name shown as the sender in a recipient's inbox (e.g. "ConceptIntel"
    # instead of the raw Gmail address itself) - see app/email_service.py. Gmail
    # SMTP still shows the real SMTP_EMAIL address alongside this name in most
    # mail clients; only a custom-domain transactional provider can hide it
    # entirely, which this app does not use.
    SMTP_FROM_NAME: str = os.getenv("SMTP_FROM_NAME", "ConceptIntel")

    # Neo4j Graph DB Configuration - remote (e.g. Neo4j AuraDB) by default, since a
    # driver connection string works the same whether it's local (bolt://) or
    # remote/TLS (neo4j+s://) - only the .env value changes, no code does.
    NEO4J_URI: str = os.getenv("NEO4J_URI", "neo4j+s://xxxxxx.databases.neo4j.io")
    NEO4J_USERNAME: str = os.getenv("NEO4J_USERNAME", "neo4j")
    NEO4J_PASSWORD: str = os.getenv("NEO4J_PASSWORD", "password")

    # OpenAI API Key & Model Configuration - only used directly by the AI Assistant
    # chatbot (app/assistant/services.py) when AI_PROVIDER=openai. Every other AI
    # call in this project (content processing, concept extraction/knowledge graph
    # building, grading, question/content generation, embeddings, image captioning)
    # goes through GENERATION_MODEL / OpenRouter instead - see OPENROUTER_API_KEY below.
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    # Gemini API Key & Model Configuration - an alternative provider for the AI
    # Assistant chatbot (app/assistant/services.py). AI_PROVIDER picks which one
    # is actually called; the other's key can stay blank.
    AI_PROVIDER: str = os.getenv("AI_PROVIDER", "openai")  # "openai" | "gemini"
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-1.5-flash")

    # Structured-generation model (content processing, concept extraction/knowledge
    # graph building, grading, question/content generation, embeddings, image
    # captioning) - see app/content_processing/generation_service.py _get_client, the one
    # shared client factory almost every one of those call sites imports from.
    # Historically always Kimi K2 via OpenRouter's OpenAI-compatible endpoint
    # (OPENROUTER_API_KEY/OPENROUTER_BASE_URL) - this setting was named KIMI_MODEL
    # back then. Renamed to GENERATION_MODEL since it's provider-agnostic: it can
    # (and currently does, via GEMINI_DIRECT below) hold a Gemini model id instead.
    #
    # GEMINI_DIRECT=true instead calls Google's own OpenAI-compatible endpoint with
    # GEMINI_API_KEY, bypassing OpenRouter entirely - the only way to actually spend
    # Google AI Studio's free-tier quota (e.g. Gemini 2.5 Flash's 1,500 free
    # requests/day) rather than OpenRouter's paid-per-token rate for the same model.
    # When enabled, GENERATION_MODEL must be a bare Gemini model id Google's endpoint
    # accepts (e.g. "gemini-2.5-flash-lite"), NOT an OpenRouter-style "google/..." id.
    GEMINI_DIRECT: bool = os.getenv("GEMINI_DIRECT", "false").lower() == "true"
    # Safety limits for ONE concept-generation run (see curriculum/llm.py RunGuard): the run stops with a clear message
    # instead of spending on. Tokens = prompt + completion across every AI call of the run (billed failures included).
    # Fireworks reasoning models (DeepSeek V4 flash...) spend their output budget on thinking; with it on, long chunks came
    # back as empty "finish_reason=length" answers (job #160: 38 calls, 363k tokens, failed). "none" = answer directly.
    # Empty string = send nothing (use for a non-reasoning model if the provider rejects the field).
    FIREWORKS_REASONING_EFFORT: str = os.getenv("FIREWORKS_REASONING_EFFORT", "none")
    RUN_MAX_TOKENS: int = int(os.getenv("RUN_MAX_TOKENS", "2500000"))
    RUN_MAX_FAILED_ROUNDS: int = int(os.getenv("RUN_MAX_FAILED_ROUNDS", "6"))  # in a row, with no success between
    # Adds X-DB-Queries / Server-Timing headers to every response (see app/profiling.py). Dev/QA only.
    PROFILE_REQUESTS: bool = os.getenv("PROFILE_REQUESTS", "false").lower() == "true"
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    OPENROUTER_BASE_URL: str = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    GENERATION_MODEL: str = os.getenv("GENERATION_MODEL", "moonshotai/kimi-k2")
    # Second Gemini model (same Google key) tried when the primary is overloaded during game
    # generation. Only used when GEMINI_DIRECT is on.
    # Minimum seconds between Gemini calls. 4.5 keeps a FREE-tier key under its 15 requests/minute
    # cap; with billing enabled on the Google project set GEMINI_MIN_INTERVAL_SECONDS=0 in .env
    # and generation runs without the forced pause between calls.
    GEMINI_MIN_INTERVAL_SECONDS: float = float(os.getenv("GEMINI_MIN_INTERVAL_SECONDS", "4.5"))
    # Model that writes concept games first. Games are long, self-contained HTML/CSS/JS programs,
    # so a full model beats the lighter GENERATION_MODEL (which produced thin, button-less games).
    GAME_MODEL: str = os.getenv("GAME_MODEL", "gemini-3.5-flash")
    # How long the game model may "think" before writing the page (Gemini direct only): minimal|low|medium|high,
    # or "" to leave the model default. Game generation was measured at ~160 s with default thinking.
    GAME_REASONING_EFFORT: str = os.getenv("GAME_REASONING_EFFORT", "low")
    # Fireworks AI (OpenAI-compatible). When FIREWORKS_API_KEY is set, animated games are written by
    # FIREWORKS_GAME_MODEL first and Gemini becomes the fallback chain.
    FIREWORKS_API_KEY: str = os.getenv("FIREWORKS_API_KEY", "")
    FIREWORKS_BASE_URL: str = os.getenv("FIREWORKS_BASE_URL", "https://api.fireworks.ai/inference/v1")
    # General model for everything except games (extraction, grading, quizzes, assistant, schedules...).
    FIREWORKS_MODEL: str = os.getenv("FIREWORKS_MODEL", "accounts/fireworks/models/llama-v3p3-70b-instruct")
    FIREWORKS_VISION_MODEL: str = os.getenv("FIREWORKS_VISION_MODEL", "accounts/fireworks/models/qwen2p5-vl-32b-instruct")
    FIREWORKS_GAME_MODEL: str = os.getenv("FIREWORKS_GAME_MODEL", "accounts/fireworks/models/qwen3-coder-480b-a35b-instruct")
    GAME_FALLBACK_MODELS: str = os.getenv("GAME_FALLBACK_MODELS", "gemini-3.5-flash,gemini-3-flash-preview,gemini-2.5-flash,gemini-3.6-flash,gemini-3.7-flash,gemini-3.8-flash,gemini-flash-latest,gemini-3.1-flash-lite")

    # Simple per-user, per-calendar-day cap on token-spending "Generate" actions
    # (content generation, question-bank generation, game generation) - a backstop
    # against one account racking up spend by clicking Generate repeatedly, not a
    # precise budget. 0 disables the cap entirely.
    DAILY_GENERATION_LIMIT: int = int(os.getenv("DAILY_GENERATION_LIMIT", "40"))

    # ---------------------------------------------------------------------
    # RAG / embeddings
    #
    # Embeddings go through OpenRouter (same key and same OpenAI-compatible
    # endpoint as every other AI call in this project) rather than a second
    # provider. Google's Generative Language API - the other candidate - is
    # geo-blocked from this deployment's region and returns
    # "400 FAILED_PRECONDITION: User location is not supported for the API use"
    # for BOTH embed_content and generate_content, so it is not a usable
    # embedding backend here regardless of the key being valid.
    #
    # EMBEDDING_DIM MUST match the declared width of ContentChunk.embedding
    # (app/database/models.py). Postgres cannot change a pgvector column's
    # dimension in place while rows exist, and this project has no Alembic -
    # Base.metadata.create_all() never alters an existing column. So changing
    # either of these two values requires running
    # `scripts/reembed_content_chunks.py`, which rebuilds the column and
    # re-embeds every chunk from the text already stored on uploaded_files.
    # Nothing needs re-uploading.
    # Default is "local": fully offline via fastembed, no API key and no per-token
    # cost. BAAI/bge-base-en-v1.5 (768-dim) is the best-quality model that still
    # runs comfortably in-process - bge-small (384-dim) is smaller but retrieves
    # measurably worse. Set EMBEDDING_PROVIDER=openrouter to use a hosted model
    # (e.g. openai/text-embedding-3-small) instead, at a small per-token cost.
    EMBEDDING_PROVIDER: str = os.getenv("EMBEDDING_PROVIDER", "local")  # "openrouter" | "local"
    EMBEDDING_MODEL: str = os.getenv("EMBEDDING_MODEL", "openai/text-embedding-3-small")
    EMBEDDING_DIM: int = int(os.getenv("EMBEDDING_DIM", "768"))
    EMBEDDING_BATCH_SIZE: int = int(os.getenv("EMBEDDING_BATCH_SIZE", "64"))
    # Used only when EMBEDDING_PROVIDER=local. Must also match EMBEDDING_DIM -
    # bge-small is 384, bge-base and nomic are 768.
    EMBEDDING_LOCAL_MODEL: str = os.getenv("EMBEDDING_LOCAL_MODEL", "BAAI/bge-base-en-v1.5")

    # Retrieval tuning. RAG_CANDIDATE_MULTIPLIER controls how many rows the SQL
    # nearest-neighbour query fetches before the similarity threshold is applied
    # in Python - without it, a strict threshold silently shrinks the result set
    # instead of searching deeper (see app/rag/retrieval.py).
    # The threshold is model-specific: on openai/text-embedding-3-small a directly
    # on-topic passage scores ~0.62, a related-but-different one ~0.34, and an
    # unrelated one ~0.13 (0.30 was the right cutoff there). BGE models (the
    # default local embedder above) score much higher across the board, so the
    # default here is 0.45 to match. Re-measure if EMBEDDING_MODEL/EMBEDDING_LOCAL_MODEL
    # changes to a different family.
    RAG_TOP_K: int = int(os.getenv("RAG_TOP_K", "5"))
    RAG_SIMILARITY_THRESHOLD: float = float(os.getenv("RAG_SIMILARITY_THRESHOLD", "0.45"))
    RAG_CANDIDATE_MULTIPLIER: int = int(os.getenv("RAG_CANDIDATE_MULTIPLIER", "4"))

    # Cosine-similarity floor for concept-graph semantic dedup (name+description
    # embeddings) - see knowledge_graph/revision_service.py compute_diff. Higher
    # than RAG_SIMILARITY_THRESHOLD on purpose: these are short, literal name+
    # description pairs (not long passages), and merging two genuinely distinct
    # concepts (e.g. "Derivative" and "Integral") is a worse failure than
    # occasionally missing a true paraphrase duplicate.
    CONCEPT_SEMANTIC_DEDUP_THRESHOLD: float = float(os.getenv("CONCEPT_SEMANTIC_DEDUP_THRESHOLD", "0.86"))

    # Vision model for image captioning during RAG ingestion. Routed through
    # OpenRouter for the same reason as embeddings.
    VISION_MODEL: str = os.getenv("VISION_MODEL", "openai/gpt-4o-mini")
    # Reads handwritten/scanned pages (student submissions, photographed notes). Needs a stronger vision model
    # than captioning does: handwriting, math and code are far beyond EasyOCR. Gemini direct only; "" disables it.
    HANDWRITING_MODEL: str = os.getenv("HANDWRITING_MODEL", "gemini-3.5-flash")

    # Redis (app-level cache: concept extraction results keyed by content hash, and
    # short-TTL caching of read-heavy graph endpoints). Not used by Airflow itself.
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    # Whether page data (analytics, the concept graph) is also kept in Redis. "auto": only when Redis answers quickly (a backend
    # hosted next to Redis); a laptop talking to a remote Redis is slower than the database, so there it stays off. "on"/"off" force it.
    REDIS_PAGE_CACHE: str = os.getenv("REDIS_PAGE_CACHE", "auto").lower()
    REDIS_CACHE_TTL_SECONDS: int = int(os.getenv("REDIS_CACHE_TTL_SECONDS", "3600"))

    # Airflow REST API (LocalExecutor, running via Docker Compose - see infra/airflow/).
    # Used to trigger the content_graph_pipeline DAG when a teacher requests graph
    # generation. If unreachable, the pipeline runs inline via FastAPI BackgroundTasks
    # instead, so the feature still works before Airflow is set up.
    AIRFLOW_BASE_URL: str = os.getenv("AIRFLOW_BASE_URL", "http://localhost:8080/api/v1")
    AIRFLOW_USERNAME: str = os.getenv("AIRFLOW_USERNAME", "airflow")
    AIRFLOW_PASSWORD: str = os.getenv("AIRFLOW_PASSWORD", "airflow")
    AIRFLOW_DAG_ID: str = os.getenv("AIRFLOW_DAG_ID", "content_graph_pipeline")

    # OCR (EasyOCR) - used as a fallback only when a page/file has no extractable
    # text layer (scanned PDFs, or plain images).
    OCR_LANGUAGES: str = os.getenv("OCR_LANGUAGES", "en")  # comma-separated EasyOCR language codes
    OCR_MIN_TEXT_LENGTH: int = int(os.getenv("OCR_MIN_TEXT_LENGTH", "20"))  # below this, treat page as "no text layer"

    # Supabase File Storage (Optional) - also the same project used for Auth (GoTrue)
    # and Postgres above, and now pgvector-based content_chunks for semantic search.
    SUPABASE_URL: str = os.getenv("SUPABASE_URL", "")
    SUPABASE_KEY: str = os.getenv("SUPABASE_KEY", "")
    SUPABASE_BUCKET: str = os.getenv("SUPABASE_BUCKET", "conceptintel-files")

    # AWS S3 File Storage (Optional - takes priority over Supabase/local when set).
    # Bucket is expected to be PRIVATE - files are read/written via authenticated
    # boto3 calls, never a public URL (see app/upload/services.py).
    AWS_ACCESS_KEY_ID: str = os.getenv("AWS_ACCESS_KEY_ID", "")
    AWS_SECRET_ACCESS_KEY: str = os.getenv("AWS_SECRET_ACCESS_KEY", "")
    AWS_REGION: str = os.getenv("AWS_REGION", "us-east-1")
    AWS_S3_BUCKET: str = os.getenv("AWS_S3_BUCKET", "")

    # Langfuse - AI/LLM call tracing (prompt, response, latency, cost). No-op if unset.
    LANGFUSE_PUBLIC_KEY: str = os.getenv("LANGFUSE_PUBLIC_KEY", "")
    LANGFUSE_SECRET_KEY: str = os.getenv("LANGFUSE_SECRET_KEY", "")
    LANGFUSE_HOST: str = os.getenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com")

    # Sentry - error/crash monitoring for the backend. No-op if unset.
    SENTRY_DSN: str = os.getenv("SENTRY_DSN", "")

    # Local Storage Upload Folder
    UPLOAD_DIR: str = os.getenv("UPLOAD_DIR", "uploads")

    @property
    def upload_path(self) -> Path:
        """Absolute local upload directory, created on first access if missing."""
        path = BASE_DIR / self.UPLOAD_DIR
        path.mkdir(parents=True, exist_ok=True)
        return path

# Single shared instance: other modules import it via "from app.config import settings".
settings = Settings()

# Fireworks AI takes over EVERY AI module when its key is set: the shared OpenAI-compatible client
# factory (generation_service._get_client), grading, quizzes, graph extraction, schedules, image
# captioning and the assistant all read these settings, so repointing them here is the one switch.
# Embeddings stay local on purpose (the pgvector column width is fixed; changing model = re-embed).
if settings.FIREWORKS_API_KEY and not settings.FIREWORKS_API_KEY.startswith("your_"):
    settings.GEMINI_DIRECT = False
    settings.OPENROUTER_API_KEY = settings.FIREWORKS_API_KEY
    settings.OPENROUTER_BASE_URL = settings.FIREWORKS_BASE_URL
    settings.GENERATION_MODEL = settings.FIREWORKS_MODEL
    settings.VISION_MODEL = settings.FIREWORKS_VISION_MODEL
    settings.AI_PROVIDER = "openrouter"
