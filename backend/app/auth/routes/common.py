"""Small helpers shared by the auth route modules (no endpoints of its own).

Covers:
- Brute-force rate-limit constants for the unauthenticated endpoints, and `_client_ip`.
- SHA-256 token hashing used for password-reset and email-verification tokens.
- `frontend_base_url` (where emailed links point), `get_user_or_404`, `ensure_account_usable`
  and `verify_account_password`, which were previously copy-pasted across several handlers.
- `supabase_auth_configured`, which looks `is_supabase_auth_configured` up on the
  `app.auth.routes` package at call time so tests that monkeypatch
  "app.auth.routes.is_supabase_auth_configured" keep working after the package split.
"""
import hashlib

from fastapi import HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.utils import verify_password
from app.config import settings
from app.database.models import User
from app.supabase_auth import verify_supabase_password

# Brute-force limits for the unauthenticated endpoints. Deliberately generous so a
# legitimate user (or a live demo) never trips them, but tight enough to make
# password / 2FA-code guessing impractical.
AUTH_RATE_WINDOW_SECONDS = 15 * 60
LOGIN_LIMIT_PER_EMAIL = 10
LOGIN_LIMIT_PER_IP = 40
TWO_FA_LIMIT_PER_IP = 15
FORGOT_LIMIT_PER_EMAIL = 5
REGISTER_LIMIT_PER_IP = 15


def _client_ip(request: Request) -> str:
    """Caller's IP, honouring X-Forwarded-For since the API sits behind a proxy
    on the hosting platform (request.client would otherwise be the proxy)."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def hash_token(raw_token: str) -> str:
    """SHA-256 a one-time token; only the hash is stored so a DB leak cannot be replayed."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def frontend_base_url() -> str:
    """Public frontend origin used to build links in emails (no trailing slash)."""
    return (settings.FRONTEND_URL or "http://localhost:5173").rstrip("/")


def supabase_auth_configured() -> bool:
    """Whether Supabase Auth is configured. Resolved through the `app.auth.routes`
    package namespace on every call (not bound at import time) so that
    monkeypatching `app.auth.routes.is_supabase_auth_configured` takes effect."""
    from app.auth import routes as _routes_pkg
    return _routes_pkg.is_supabase_auth_configured()


def get_user_or_404(db: Session, user_id: int) -> User:
    """Load a user by id or raise the standard 404 'User not found'."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


def ensure_account_usable(user: User) -> None:
    """Reject suspended (403) and unverified (403) accounts, in that order. Shared by
    get_current_user and login so both give the exact same messages."""
    ensure_account_active(user)
    # Unverified accounts cannot use the API at all (login already refuses them; this
    # also covers any token that predates verification). The frontend sends the
    # user to /verify-email when it sees this message.
    if not user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email address before signing in. Check your inbox for the verification link, or request a new one.",
        )


def ensure_account_active(user: User) -> None:
    """Reject a suspended account (403). Also used on its own by Google sign-in."""
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account is not active. Please contact support."
        )


def verify_account_password(user: User, email: str, password: str) -> bool:
    """Check a password against the account's credential store: Supabase Auth for
    linked accounts, the legacy local bcrypt hash otherwise."""
    if user.supabase_uid:
        return verify_supabase_password(email, password)
    return bool(user.hashed_password) and verify_password(password, user.hashed_password)
