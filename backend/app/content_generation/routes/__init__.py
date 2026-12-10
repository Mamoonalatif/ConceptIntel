"""Content-generation API routes (mounted under /courses).

Generate flashcards/quizzes/study guides/assignment drafts for a concept (sync or as a
background job), list/edit/refine/review them, turn an assignment draft into a real
Assignment, and let students attempt approved quizzes.

The single `router` (prefix /courses, tag "Content Generation") is assembled from the
sub-routers below; names other modules used to import from the old single-file module are
re-exported here.

  generate.py     POST content/generate, content/generate-async
  sources.py      POST content/extract-source
  jobs.py         GET  content/jobs, content/jobs/{job_id}
  library.py      content-concepts, list/read/attempts/edit/refine/review/delete
  assignments.py  GET assignment-docx, POST create-assignment
  quiz.py         POST attempt
"""
from fastapi import APIRouter

from app.courses.access import get_course_or_404 as _get_course_or_404  # noqa: F401
from app.content_generation import service as generation_service  # noqa: F401
from app.content_generation.jobs import run_generation_job  # noqa: F401
from app.content_generation.routes.common import (  # noqa: F401
    _get_owned_content, _to_out, _lookup_concept_node, _resolve_target_concept,
)
from app.content_generation.routes.generate import generate_content, generate_content_async  # noqa: F401
from app.content_generation.routes.sources import (  # noqa: F401
    SOURCE_EXTENSIONS, MAX_SOURCE_BYTES, MAX_SOURCE_CHARS, extract_source_text,
)
from app.content_generation.routes.jobs import list_generation_jobs, get_generation_job  # noqa: F401
from app.content_generation.routes.library import (  # noqa: F401
    list_generatable_concepts, list_content, get_content, list_content_attempts,
    edit_content, refine_content, review_content, delete_content,
)
from app.content_generation.routes.assignments import (  # noqa: F401
    download_assignment_docx, create_assignment_from_content,
)
from app.content_generation.routes.quiz import submit_quiz_attempt  # noqa: F401

from app.content_generation.routes import generate, sources, jobs, library, assignments, quiz

router = APIRouter(prefix="/courses", tags=["Content Generation"])
# Same order the endpoints had in the original single module.
for _sub in (generate, sources, jobs, library, assignments, quiz):
    router.include_router(_sub.router)
