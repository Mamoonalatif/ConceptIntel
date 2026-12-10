"""Authentication and user-management routes (mounted at /api/auth).

This package replaces the former single `app/auth/routes.py`. The endpoints are split by
responsibility into sub-modules, each with its own plain `APIRouter()`; this file builds
the one public `router` (prefix "/auth", tag "Authentication") from them:

- registration.py  - register, email verification (link / code / resend)
- session.py       - login, /me, refresh, logout-all
- two_factor.py    - TOTP 2FA setup/enable/disable/verify-login
- google.py        - Google sign-in (+ certs cache prewarmed at app start-up)
- password.py      - change / forgot / reset password
- avatar.py        - profile photo upload / delete / serve
- staff.py         - teacher requests, staff provisioning, staff roles and scope
- users_admin.py   - admin user list/edit/delete/export, status, activity log
- dependencies.py  - get_current_* guards and coordinator scopes (no endpoints)
- common.py        - shared helpers and rate-limit constants (no endpoints)

Everything other modules (and tests) import from `app.auth.routes` is re-exported below,
e.g. `from app.auth.routes import get_current_user, router`.
"""
from fastapi import APIRouter

# Names resolved on this package (tests monkeypatch "app.auth.routes.is_supabase_auth_configured";
# see common.supabase_auth_configured, which looks it up here at call time).
from app.supabase_auth import is_supabase_auth_configured  # noqa: F401

from app.auth.routes.common import (  # noqa: F401
    AUTH_RATE_WINDOW_SECONDS, LOGIN_LIMIT_PER_EMAIL, LOGIN_LIMIT_PER_IP, TWO_FA_LIMIT_PER_IP,
    FORGOT_LIMIT_PER_EMAIL, REGISTER_LIMIT_PER_IP, _client_ip,
)
from app.auth.routes.dependencies import (  # noqa: F401
    oauth2_scheme, get_current_user, get_current_teacher, get_current_student, get_current_admin,
    ProgramScope, CourseScope, resolve_program_ids, resolve_catalog_ids,
    _is_program_coordinator, _is_course_coordinator,
    get_current_program_coordinator, get_current_course_coordinator, get_current_course_manager,
)
from app.auth.routes.google import (  # noqa: F401
    _CachedGoogleCertsRequest, _google_request_session, _prewarm_google_certs_cache,
    _link_supabase_user_background,
)
from app.auth.routes.password import RESET_TOKEN_TTL, _hash_reset_token  # noqa: F401
from app.auth.routes.registration import (  # noqa: F401
    VERIFICATION_TOKEN_TTL, MAX_VERIFICATION_CODE_ATTEMPTS, _hash_verification_token,
    _send_verification_email,
)
from app.auth.routes.session import _issue_tokens_for_user  # noqa: F401
from app.auth.routes.avatar import AVATAR_EXTENSIONS, MAX_AVATAR_SIZE  # noqa: F401
from app.auth.routes.staff import PROMOTABLE_ROLES, _create_staff_account  # noqa: F401

from app.auth.routes import (
    avatar, google, password, registration, session, staff, two_factor, users_admin,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])
router.include_router(registration.router)
router.include_router(session.router)
router.include_router(two_factor.router)
router.include_router(google.router)
router.include_router(password.router)
router.include_router(avatar.router)
router.include_router(staff.router)
router.include_router(users_admin.router)
