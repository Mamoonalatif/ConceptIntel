# ConceptIntel — System Documentation with Code Evidence

Every claim below names the file (and line) that proves it. Line numbers were read from the
code on 2026-10-01 and can shift slightly as files change; the **Verification** section at the
end gives commands to re-check each claim yourself.

Paths are relative to `backend/` unless they start with `frontend/`.

---

## 1. Architecture at a glance

| Layer | Technology | Evidence |
|---|---|---|
| Backend API | FastAPI | `requirements.txt:1`, `app/main.py` mounts every router under `/api` |
| Relational database | SQL via SQLAlchemy (Supabase Postgres) | `requirements.txt:3`, `app/database/models.py` |
| Vector search | pgvector inside that same Postgres | `requirements.txt:36`, `app/database/models.py:359` (`Vector(settings.EMBEDDING_DIM)`) |
| Graph database | Neo4j (Aura cloud), driver `neo4j` 5.18 | `requirements.txt:13`, `app/knowledge_graph/services.py` |
| Graph drawing | React Flow | `frontend/package.json:22`, `frontend/src/pages/KnowledgeGraph.tsx:9` |
| LLM | Gemini 3.5 Flash-Lite (`GENERATION_MODEL`), via Google's OpenAI-compatible endpoint | `app/config.py:106` (default), live value checked at runtime: `GENERATION_MODEL=gemini-3.5-flash-lite`, `GEMINI_DIRECT=True` |
| Embeddings | `BAAI/bge-base-en-v1.5`, 768-dim, run locally via fastembed | `app/config.py:138-144`, `app/rag/embeddings.py:89-96` |
| OCR | Tesseract / EasyOCR | `requirements.txt:25,29`, `app/content_processing/ocr_service.py` |
| Observability | Langfuse tracing, Sentry | `app/observability.py`, `requirements.txt:42-43` |
| Background orchestration | Airflow if reachable, else FastAPI BackgroundTasks | `app/content_processing/routes.py:35,104-108` |

**Two databases, two jobs.** Postgres holds users, courses, files, text chunks + vectors, CLOs/PLOs,
chat history, review state. Neo4j holds only the concept graph (nodes and prerequisite links).

---

## 2. How the chatbot works

**Short answer:** the chatbot does **not** connect to Neo4j. It reads from **Postgres** (chat history
and the vector-searchable course text) and calls the LLM. Proof: searching `app/assistant/` and
`app/rag/` for "neo4j" returns nothing.

### Request flow (file → function)
1. `POST /api/assistant/messages` — `app/assistant/routes.py:37` `send_message`.
2. Loads the user's chat history from Postgres (`ChatMessage` table) — `routes.py:50-55`; saves the
   new user message — `routes.py:57-60`.
3. `generate_assistant_reply` — `app/assistant/services.py:254`.
4. **Retrieval (RAG):** `_grounded_content` — `services.py:123`:
   - `_accessible_course_ids` (`services.py:101`) decides which courses' material the user may search:
     courses they teach, or are actively enrolled in; admins/coordinators see all.
   - `retrieve(...)` from `app/rag/retrieval.py:56` embeds the question and runs a pgvector query.
   - If nothing relevant is found, or retrieval raises, the question is sent **without** excerpts
     (`services.py:137-140`).
   - If relevant chunks exist they are appended as "Course material excerpts"
     (`services.py:141`).
5. The prompt is sent to the configured provider (`AI_PROVIDER=gemini`) with an OpenRouter fallback
   (`services.py:277-292`). The last 20 messages are included (`HISTORY_WINDOW`, `services.py:72`).
6. The reply is saved as a `ChatMessage` and returned (`routes.py:64-69`).
7. **Sources shown to the user:** the retrieved citations are returned with the reply
   (`services.py` `sources_out`, `app/assistant/schemas.py` `ChatSource`) and rendered in
   `frontend/src/pages/AssistantPage.tsx` under "Sources from your course material".

### Hallucination controls
- Similarity threshold 0.45 — a question with no close match gets no excerpts (`app/config.py:157`,
  `app/rag/retrieval.py:88-91,120-121`).
- System prompt tells the model to ground answers in excerpts, say which it used, and admit when the
  material doesn't cover the question (`app/assistant/services.py` `SYSTEM_PROMPT`, line ~46).
- Citations are attached to every retrieved chunk (`app/rag/metadata.py:22` `build_citation`).
- Access scoping: a user can only retrieve from their own courses (`services.py:101-120`).

### Live test (run 2026-10-01 against PF101, course 18)
| Question | Chunks returned | Scores |
|---|---|---|
| "What is the fetch-decode-execute cycle?" | 5 | 0.628, 0.624, 0.549, … (the second chunk contains the "Decode" explanation) |
| "Who won the 1998 football world cup?" | 0 | below threshold |

Database state: `content_chunks` has 32 rows, all for course 18 (`PF_CH01.pdf`); outline files have
`rag_status = Skipped` by design.

---

## 3. RAG implementation (ingestion → retrieval)

### 3.1 Ingestion — `app/rag/pipeline.py:52` `process_file_for_rag`
Triggered by the upload background task (`app/upload/routes.py`, after text extraction).

| Step | What happens | Evidence |
|---|---|---|
| Skip outlines | Outline files are never embedded: they are tables of contents that would score moderately against every query and push out real explanations | `pipeline.py:14-23,71-77` |
| Clean | unicode normalise, de-hyphenate, strip repeated headers/footers | `app/rag/cleaning.py:63` `clean_for_rag` |
| Chunk | recursive paragraph→sentence→word split, target 450 tokens, min 100, max 900, 15% overlap; tables kept whole | `app/rag/chunking.py:22-25` |
| Image captions | images in PDF/PPTX/DOCX captioned by a vision model and stored as extra chunks | `pipeline.py:85-93`, `app/rag/images.py` |
| Exact dedup | SHA-256 of normalised text | `pipeline.py:99`, `app/rag/dedup.py:15`, `chunking.py:45-46` |
| Embed | `BAAI/bge-base-en-v1.5` locally; input includes course and file name | `pipeline.py:101-102`, `app/rag/metadata.py:12`, `app/rag/embeddings.py:89-96,194` |
| Semantic dedup | near-duplicate chunks removed by embedding similarity | `pipeline.py:104`, `dedup.py:28` |
| Store | `ContentChunk` rows in pgvector; re-ingesting **replaces** old chunks in one transaction | `pipeline.py:106-132`, `pipeline.py:25-32` |

### 3.2 Retrieval — `app/rag/retrieval.py:56` `retrieve`
1. Embed the query (`embed_query`, `retrieval.py:94`, `embeddings.py:220`).
2. SQL nearest-neighbour search using pgvector cosine distance, restricted to the allowed courses and
   `material_kind == "material"` (`retrieval.py:96-107`).
3. Fetch `top_k × 4` candidates, then apply the similarity threshold in Python and trim to top 5
   (`retrieval.py:11-18,92,118-137`; settings `RAG_TOP_K=5`, `RAG_CANDIDATE_MULTIPLIER=4`,
   `RAG_SIMILARITY_THRESHOLD=0.45`).
4. Each result carries `score`, `page_number`, `section_heading`, and a human-readable `citation`.

### 3.3 Other consumers of the same retrieval
`retrieve` is also used by content generation, grading and the question bank (single-course),
`retrieve_for_concept` (`retrieval.py:141`), and the semantic search endpoint
(`app/upload/routes.py`, `search_course_content`).

### 3.4 Why this embedding model
Documented in `app/config.py:114-157`: runs offline with no API cost; Google's embedding API was
geo-blocked from the deployment region; `bge-base` retrieves better than `bge-small` while still
running in-process; threshold 0.45 was set for BGE's higher score range. *Not yet measured:* a
head-to-head retrieval benchmark against other embedders on this project's own data.

---

## 4. Knowledge-graph creation (end to end)

**Model.** Nodes are `Concept {catalog_id, name, description, difficulty, importance_score, …}`;
edges are `PREREQUISITE` (direction: prerequisite → dependent, see
`app/knowledge_graph/services.py:403-425`). Node ids are `"{catalog_id}_{name}"` (`services.py:26-30`).
The graph is **per catalog subject**, shared by every section of that subject.

### Pipeline (`app/content_processing/pipeline_service.py`)
Entry: `POST /api/content-processing/...` (`app/content_processing/routes.py`) creates a
`GraphBuildJob`; Airflow is tried first, otherwise `run_pipeline_sync` runs in-process
(`routes.py:35,103-108`, `pipeline_service.py:163-172`).

| Stage | Function | What it does |
|---|---|---|
| 1 | `stage_extract_text` (`:64`) | gathers already-extracted text of completed course files |
| 2 | `stage_clean_and_structure` (`:109`) → `clean_and_structure_chunk` (`generation_service.py:539`) | the LLM cleans OCR noise and returns concepts with description, difficulty, prerequisites as JSON; course outline text is given as context (first 8,000 chars, `:43`) |
| 3 | `stage_diff_and_propose` (`:142`) | `compute_diff` (`revision_service.py:89`) compares with the live graph; result stored as a `GraphRevision` |

### Quality controls on LLM output (`app/content_processing/generation_service.py`)
- System prompt: `_build_system_prompt` (`:229`), forbids administrative/filler concepts.
- Blacklist and regex filters for junk like "Credit Hours", "Code PHY", "Semester No":
  `_NEVER_A_CONCEPT` (`:366`), `_NEVER_A_CONCEPT_PATTERNS` (`:397`).
- `_sanitize_extraction` (`:467`): single-line names, no self-prerequisites, de-duplication,
  prerequisites normalised.
- 3 retries on malformed JSON or empty output, with rate-limit back-off (`:593-658`); results cached.
- Duplicate detection against the existing graph: lexical, then **semantic** (embedding cosine
  threshold `CONCEPT_SEMANTIC_DEDUP_THRESHOLD`) — `revision_service.py:29-88`.

### Human approval chain (`app/knowledge_graph/revision_service.py`)
1. `create_revision` (`:174`): proposal saved as `PendingTeacherReview`. **Nothing is written to Neo4j.**
2. `teacher_review` (`:192`): teacher confirms (optionally editing) or rejects.
3. `coordinator_decide` (`:232`): the course coordinator approves or rejects. Only on approval does
   `merge_diff_into_graph` (`:316`, called at `:248`) write to Neo4j, using batched `MERGE`
   statements (`knowledge_graph/services.py:206-260`). The docstring at `:233-236` states this is the
   only place unreviewed pipeline output reaches the graph.
4. On approval: concepts are auto-tagged with CLOs (`:256-260`), every course section of the subject
   is flagged `graph_status = Approved` (`:269-271`), and the teacher is notified (`:292-309`).

Evidence in the live database: `graph_revisions` ids 4 and 5 are `Approved` (initial graphs for
subjects 7 and 5); id 6 is `PendingTeacherReview`.

### Manual edits
Add/edit/delete a concept or link goes through `GraphEditProposal`, also needing coordinator approval
(`app/knowledge_graph/routes.py:160-423,700-716`, applied by `revision_service.py:372-413`).

### Display
`GET /api/graph/course/{id}` (`knowledge_graph/routes.py:37`) → React Flow in
`frontend/src/pages/KnowledgeGraph.tsx`. Students only see a graph whose status is Approved.

---

## 5. Outcome-based education chain (concept → CLO → PLO → score)

| Link | How it is created | Evidence |
|---|---|---|
| Outline → CLOs | AI extracts CLOs from the uploaded outline | `app/outcomes/ai_service.py:70`, `app/outcomes/services.py:241`; triggered at upload `app/upload/routes.py` or by the manual endpoint `app/outcomes/routes.py:221` |
| CLO → PLO | AI maps CLOs to the program's existing PLOs (never invents PLOs); editable | `ai_service.py:118`, `services.py:330-335`, `routes.py:186`; table `clo_plo_map` (`models.py:1398`) |
| Concept → CLO | AI tags concepts, batches of 40; teacher can edit | `ai_service.py:166`, `services.py:368`, `routes.py:278`; table `concept_clo_map` (`models.py:1413`); mirrored into Neo4j by `sync_concept_clo_links` (`services.py:135`) |
| Graded work → CLO score | grading a CLO-tagged rubric criterion or an exam writes evidence and updates attainment | `app/assignments/routes.py:923,960`, `app/exams/routes.py:358,380`, tables `CLOAttainment*` (`models.py:1507-1545`) |
| CLO → PLO score | plain average of the student's CLO scores that map to the PLO; unassessed CLOs are excluded | `app/outcomes/services.py:206-238` |

State on 2026-10-01 for PF101 (catalog 5): 4 CLOs; 48 of 50 concepts linked to ≥1 CLO
(CLO1 46, CLO2 18, CLO3 1, CLO4 4). The attainment tables are empty — no graded work yet.

---

## 6. Model selection evidence

Script: `scripts/benchmark_models.py` (uses the app's real extraction prompt; no DB/Neo4j access).
Reports are saved in `benchmarks/`.

| Model | Valid JSON | Latency | Concepts | Junk | Notes |
|---|---|---|---|---|---|
| gemini-3.5-flash-lite (**current**) | 3/3 | ~5–7 s | ~10–11 | 0% | clean, fast |
| gemini-2.5-flash | 2/3 | ~34 s | 37 | 0% | one malformed-JSON run, 5× slower |
| gemini-2.5-flash-lite | 0/3 | n/a | n/a | n/a | no longer offered to new users |
| qwen3.8-27b :free | 0/3 | n/a | n/a | n/a | token exhaustion / rate limits |
| gemma-4-26b :free | 0/3 | n/a | n/a | n/a | rate-limited |
| nemotron-3-super :free | 1/3 | ~59 s | 24 | 0% | invalid JSON on 2 runs |
| liquid lfm-2.5-2.6b :free | 3/3 | ~60 s | 5 | 0% | low coverage |

Honest limits: one short sample, 3 runs each, free-tier rate limits affected some failures, Kimi K2.5
was not run (no free tier; ~US$0.45/M in, ~US$2.25/M out on OpenRouter). Flash-Lite extracts fewer
concepts than 2.5-flash, so coverage vs a lecturer's list has not been measured.
History: the code originally used Kimi K2 (`config.py:92-95`, `:106`) and records problems with
reasoning-model token exhaustion at `generation_service.py:606-617`.

---

## 7. Other capabilities (module → proof)

| Capability | Module | Evidence of scope |
|---|---|---|
| Auth: register, login, 2FA, Google sign-in, password reset, email verification, staff management | `app/auth/` | `routes.py` 36 endpoints; tests in `tests/test_auth_hardening.py` |
| Role-based access (admin, program coordinator, course coordinator, teacher, student) | `app/courses/access.py` | `assert_course_access`, `coordinator_covers_course` — coordinators only see assigned courses |
| Programs & course catalog | `app/programs/`, `app/courses/` | catalog entries per program; coordinator assignment tables (`models.py:642-688`) |
| Enrollment by code, prerequisites check, enrollment window | `app/enrollment/` | `services.py:56` enforces `enrollment_end` |
| Assignments with rubrics, AI grading → teacher review → approval | `app/assignments/` | `grading_service.py`, `rubric_service.py`, 18 endpoints |
| Exams and question bank | `app/exams/`, `app/question_bank/` | teacher builds, server grades |
| AI content generation (quizzes, flashcards, study guides, assignment drafts) | `app/content_generation/` | sync + background jobs, daily cap `DAILY_GENERATION_LIMIT=40` (`config.py:112`) |
| Study mode (Learn/Test/Match), practice tests | `app/study/`, `app/practice/` | built over approved material |
| Mastery tracking & adaptive revision plan | `app/mastery/`, `app/adaptive_engine/` | per-student, per-concept scores |
| Gamification (points, badges, leaderboard) + live quiz rooms | `app/gamification/`, `app/live/` | WebSocket play in `live/routes.py` |
| Analytics (course, platform, student progress) | `app/analytics/` | cached heavy queries |
| Class stream, announcements, materials, meetings, comments, calendar, schedule, notifications | respective modules | one router file each |
| AI assistant (RAG chatbot) | `app/assistant/` | section 2 |

---

## 8. Security & robustness features
- Course-scoped access control with coordinator scoping (`app/courses/access.py`).
- Upload validation by file content, not extension (`app/rag/validation.py:30`).
- Rate limiting (`app/core/rate_limit.py`) and caching (`app/core/cache.py`, `simple_cache.py`).
- Free-tier throttle for Gemini calls: 4.5 s spacing (`generation_service.py:326-343`).
- Validation errors return readable JSON, not crashes (`app/main.py` handler near line 200).
- Best-effort steps (RAG, CLO extraction) do not fail an upload; CLO-extraction failures now notify
  the teacher (`app/upload/routes.py` `_notify_clo_extraction_failed`).

## 9. Known limitations (state them before an examiner does)
- Approved revisions only add; leftover junk nodes need `scripts/prune_junk_concepts.py` (dry run by default).
- Chat sources are shown on the live reply only; they are not stored in history.
- The outline text given to the model is truncated at 8,000 characters (`pipeline_service.py:43`).
- PLO attainment is a simple average; no attainment data exists until work is graded.
- Embedding model choice has not been benchmarked against alternatives on this data.
- Automated tests are few (`tests/`: about 14 test functions).

---

## 10. Verification commands (run from the repo root)

```bash
# Chatbot never touches Neo4j (expect: no output)
grep -rn -i "neo4j" backend/app/assistant backend/app/rag

# Chatbot retrieval + sources
grep -n "_grounded_content\|sources_out\|HISTORY_WINDOW" backend/app/assistant/services.py

# RAG ingestion order and outline skipping
grep -n "clean_for_rag\|chunk_document\|dedup_exact\|embed_texts\|dedup_semantic\|outline" backend/app/rag/pipeline.py

# Retrieval: threshold, top-k, pgvector cosine query
grep -n "cosine_distance\|RAG_TOP_K\|RAG_SIMILARITY_THRESHOLD" backend/app/rag/retrieval.py backend/app/config.py

# Graph is only written at coordinator approval (expect one call site)
grep -rn "merge_diff_into_graph" backend/app

# Chunk sizing
sed -n 22,25p backend/app/rag/chunking.py

# Junk-concept filter
grep -n "_NEVER_A_CONCEPT" backend/app/content_processing/generation_service.py

# Concept→CLO→PLO roll-up
grep -n "def recompute_plo_attainment" -A32 backend/app/outcomes/services.py

# Reproduce the model comparison (free Gemini tier only)
cd backend && python scripts/benchmark_models.py --runs 3
```
