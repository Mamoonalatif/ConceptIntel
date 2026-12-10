"""Assignments API: teachers create/edit assignments and rubrics and run the AI-grade ->
review -> approve workflow; students submit files and see only approved grades.
Downstream effects (mastery, CLO/PLO attainment, points, notifications) run on approval.

The single public `router` (prefix "/courses", tag "Assignments") is assembled here from
the per-responsibility modules:
- assignments  - assignment CRUD, attachments, reassign, roster
- rubrics      - AI-drafted / teacher-edited rubrics
- submissions  - student hand-ins, teacher submission list/download
- analytics    - similarity check, class-wide misconceptions
- grading      - AI grading and the override/approve/reject review gate
- notifications / _common / _serializers - shared helpers (no endpoints)

Every name the old single-file module exposed is re-exported so existing imports and
test monkeypatches of "app.assignments.routes.<name>" keep working.
"""
from fastapi import APIRouter

from app.courses.access import get_course_or_404 as _get_course_or_404  # noqa: F401  (kept for compatibility)
from app.assignments.routes import assignments, rubrics, submissions, analytics, grading
from app.assignments.routes._common import (  # noqa: F401
    SUPPORTED_EXTENSIONS, MAX_FILE_SIZE, MAX_TEXT_SUBMISSION_CHARS, GRADING_LOCK_TIMEOUT_SECONDS,
    RUBRIC_SUM_TOLERANCE, _read_and_validate_upload, _is_past_due, _active_student_ids,
    _get_owned_assignment, _get_submission_or_404,
)
from app.assignments.routes._serializers import (  # noqa: F401
    _student_facing_submission, _concept_feedback, _submission_status, _to_response,
    _submission_to_response, _submission_misconceptions,
)
from app.assignments.routes.notifications import _notify_assignment_posted_background  # noqa: F401
from app.assignments.routes.rubrics import _rubric_to_out  # noqa: F401
from app.assignments.routes.grading import _acquire_grading_lock, _release_grading_lock  # noqa: F401

router = APIRouter(prefix="/courses", tags=["Assignments"])
router.include_router(assignments.router)
router.include_router(rubrics.router)
router.include_router(submissions.router)
router.include_router(analytics.router)
router.include_router(grading.router)
