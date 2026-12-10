# ConceptIntel backend - how it is organised

FastAPI + SQLAlchemy (Supabase Postgres + pgvector), Neo4j (knowledge graph), Redis (cache), Fireworks/Gemini (AI).

## Finding the code behind a button

1. Open **[UI_TO_API_MAP.md](UI_TO_API_MAP.md)** - one row per button/handler:
   `frontend file -> button -> service call (services/api.ts) -> HTTP request -> backend function`.
2. Open that backend function. Directly above every route handler there is a generated comment, e.g.
   `# UI→API: ClassStream.tsx · "Post" button (handlePost) → announcementService.create`.
3. The handler is thin: it checks permissions (shared guards in `app/courses/access.py`), calls a
   *service* module that holds the logic, and returns a response schema.

Both the map and the comments are regenerated with `python scripts/build_ui_map.py --annotate`
(never edit those lines by hand).

## Layers (request flows top to bottom)

| Layer | Where | Job |
|---|---|---|
| Entry | `app/main.py` | creates the app, CORS, global error handler, mounts every router |
| Routes | `app/<feature>/routes.py` or `routes/` package | URL, auth guard, validation, call service |
| Schemas | `app/<feature>/schemas.py` | request / response shapes (what the frontend sees) |
| Services | `service(s).py`, `generation_service/`, `graph_store/` ... | the real logic (AI calls, grading, graph edits) |
| Models | `app/database/models/` (users, courses, content, assignments, assessment, gamification, graph, outcomes, ...) | database tables |
| Shared | `app/courses/access.py`, `app/core/` | course guards, caching, difficulty vocabulary, config |

## Feature -> folder

| Frontend area | Backend folder |
|---|---|
| Login, register, profile, 2FA, admin users | `app/auth/routes/` (registration, session, two_factor, google, password, avatar, staff, users_admin) |
| Courses, enrollment, programs | `courses/`, `enrollment/`, `programs/` |
| Upload / process course files | `upload/routes/`, `content_processing/` (AI extraction), `rag/` |
| Knowledge graph (teacher + student map) | `knowledge_graph/routes/`, `knowledge_graph/graph_store/` (Neo4j), `revision_service/`, `adaptive_engine/` |
| Content Studio (MCQs, flashcards, guides) | `content_generation/routes/`, `content_generation/service/` (prompts, generators) |
| Assignments, rubrics, grading | `assignments/routes/` |
| Exams, question bank, practice, live quiz, study | `exams/`, `question_bank/`, `practice/`, `live/`, `study/` |
| Games, points, badges | `gamification/` |
| AI assistant chat | `assistant/` |
| Announcements, stream, meetings, schedule, notifications | `announcements/`, `stream/`, `meetings/`, `schedule/`, `notifications/` |
| Outcomes (CLO/PLO), analytics | `outcomes/`, `analytics/`, `curriculum/` |

## Safety net: the API contract

The frontend only depends on URLs, methods and request/response shapes. `python scripts/api_contract.py`
compares the live OpenAPI document with `api_contract.json`; it prints `API UNCHANGED` when a refactor
did not alter anything the frontend can see. Run it after any backend change.
