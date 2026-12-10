# ConceptIntel frontend - how it is organised

React 19 + Vite + TypeScript + Tailwind. Talks to the FastAPI backend only through `src/services`.

## Where things live

| Folder | What it holds |
|---|---|
| `src/pages/` | one file per route/screen (Login, TeacherDashboard, CourseDetail, KnowledgeGraph, ...) |
| `src/components/` | reusable feature widgets used inside pages (Assignments, ClassStream, ContentGeneration, StudyModes, ...); `content/` = Content Studio pieces |
| `src/services/` | **all backend calls**, one file per feature (see below) |
| `src/context/`, `src/contexts/` | AuthContext (login state, token storage), ThemeContext |
| `src/hooks/` | reusable hooks (`useAutoRefresh`) |
| `src/lib/` | small pure helpers: `apiError` (readable error text), `time`, `difficulty`, `download`, `validators`, `graphLayout`, ... |

## Services (the frontend half of the UI -> API map)

`services/http.ts` is the one axios instance (base URL, auth header, automatic token refresh, short GET cache).
Each `services/<feature>.ts` wraps that feature's endpoints as typed functions, e.g. `contentGeneration.ts`
-> `contentGenerationService.generateAsync()` -> `POST /courses/{id}/content/generate-async`.
`services/api.ts` is only a barrel that re-exports everything, so pages import
`import { xService } from '../services/api'` and never need to know the file split.

| File | Services |
|---|---|
| auth | authService (login, register, 2FA, profile, avatar) |
| courses / enrollment / uploads | courseService, enrollmentService, uploadService |
| admin | programService, adminService, programCoordinatorService, courseCoordinatorService |
| graph | graphService, contentProcessingService |
| contentGeneration | contentGenerationService |
| assignments | assignmentService |
| assessment | questionBankService, examService, liveQuizService |
| study / practice | studyService, practiceService, gameService, gamificationService |
| adaptive / analytics / outcomes / curriculum | adaptiveEngineService, analyticsService, outcomesService, curriculumService |
| stream | announcement, material, meeting, stream, student, calendar, contact services |
| notifications / schedule / assistant | notification(+preferences) services, scheduleService, assistantService |

To trace a button: find its handler in the page/component, note the `xService.fn` it calls, open that
file in `services/`, read the URL, then look it up in `backend/docs/UI_TO_API_MAP.md`.

## Conventions
- Never call axios directly in a component - add a function to the matching `services/<feature>.ts`.
- Shared constants/helpers go in `src/lib` (e.g. `DIFFICULTIES` and `badgeClassFor` in `lib/difficulty.ts`).
- Show backend errors with `lib/apiError.ts` rather than a generic "Failed" message.
