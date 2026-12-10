"""Google sign-in (Google Identity Services ID token).

Endpoints (mounted under /api/auth):
- POST /google - sign in, or self-register as a student, with a Google ID token.

Also holds the in-process cache for Google's public signing certs
(`_CachedGoogleCertsRequest`, `_google_request_session`) and `_prewarm_google_certs_cache`,
which app.main calls at start-up.
"""
import secrets
import threading
import time
from typing import Union

from fastapi import APIRouter, Depends, HTTPException, status
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.routes.common import ensure_account_active, supabase_auth_configured
from app.auth.routes.session import _issue_tokens_for_user
from app.auth.schemas import GoogleAuthRequest, Token, TwoFactorRequiredResponse
from app.auth.utils import create_two_factor_pending_token, hash_password
from app.config import settings
from app.database.connection import SessionLocal, get_db
from app.database.models import User
from app.supabase_auth import get_or_create_supabase_user_by_email, update_supabase_user_password

router = APIRouter()


class _CachedGoogleCertsRequest:
    """Wraps google.auth.transport.requests.Request() and caches its GET
    responses in-process for CACHE_SECONDS. google_id_token.verify_oauth2_token
    fetches Google's public signing certs over the network on every single call
    with no caching of its own - Google's certs endpoint rotates keys roughly
    daily, so re-fetching them on every login was adding a full network round
    trip (observed several seconds) to every Google sign-in for no benefit.
    Only ever used for that one certs URL in this app, so blanket-caching every
    GET this object makes is safe."""
    CACHE_SECONDS = 3600

    def __init__(self):
        self._inner = google_requests.Request()
        self._cache: dict = {}  # url -> (expires_at, response)

    def __call__(self, url, method="GET", body=None, headers=None, **kwargs):
        if method.upper() != "GET" or body is not None:
            return self._inner(url, method=method, body=body, headers=headers, **kwargs)
        cached = self._cache.get(url)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        response = self._inner(url, method=method, body=body, headers=headers, **kwargs)
        self._cache[url] = (time.monotonic() + self.CACHE_SECONDS, response)
        return response


_google_request_session = _CachedGoogleCertsRequest()


def _prewarm_google_certs_cache() -> None:
    """Fetches Google's OAuth certs once, eagerly, so the cache above is already
    warm before any real user signs in. Without this, the FIRST Google sign-in
    after every server start/reload (in dev, that is every code change) pays a
    real network round trip to googleapis.com fetching certs - synchronously,
    inside that user's login request - stacking on top of the same "first
    request after a restart" cold-start cost the DB keep-alive ping above exists
    to avoid. Runs in a background thread from the startup event so it never
    delays the app becoming ready to serve requests; best-effort, since a failure
    here just means the first real login fetches certs itself instead."""
    if not settings.GOOGLE_CLIENT_ID:
        return
    try:
        _google_request_session(google_id_token._GOOGLE_OAUTH2_CERTS_URL)
    except Exception as e:
        print(f"Warning: could not prewarm Google OAuth certs cache: {e}")


def _link_supabase_user_background(user_id: int, email: str, full_name: str) -> None:
    """Runs off the request thread with its own DB session (the request's `db` is
    closed as soon as the response is sent, well before this would otherwise still
    be running) - see the call site in google_login for why this is backgrounded."""
    bg_db = SessionLocal()
    try:
        supabase_uid = get_or_create_supabase_user_by_email(email, full_name)
        user = bg_db.query(User).filter(User.id == user_id).first()
        if user:
            user.supabase_uid = supabase_uid
            bg_db.commit()
    except Exception as e:
        print(f"Warning: failed to link Supabase auth user for {email}: {e}")
    finally:
        bg_db.close()


# UI→API: AuthContext.tsx · loginWithGoogle() → authService.google
@router.post("/google", response_model=Union[Token, TwoFactorRequiredResponse])
def google_login(payload: GoogleAuthRequest, db: Session = Depends(get_db)):
    """Sign in (or self-register as a student) using a Google ID token obtained by the
    frontend via Google Identity Services. Mirrors /register's rule that public
    self-registration is student-only - an existing teacher/admin can still link their
    account by signing in with Google using the same email, but a brand new Google
    sign-in always creates a student account."""
    if not settings.GOOGLE_CLIENT_ID:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google sign-in is not configured on this server.",
        )

    try:
        claims = google_id_token.verify_oauth2_token(
            payload.id_token, _google_request_session, settings.GOOGLE_CLIENT_ID
        )
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Google credential.",
        )

    email = claims.get("email")
    if not email or not claims.get("email_verified"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google account email is missing or unverified.",
        )
    google_sub = claims["sub"]
    full_name = claims.get("name") or email.split("@")[0]

    # Case-insensitive lookup: Google's ID token returns the account's email in
    # whatever case it was originally registered with there, which does not
    # necessarily match the case an admin typed in when provisioning a
    # teacher/coordinator account locally (email delivery is case-insensitive,
    # so people don't treat case as meaningful). An exact-case match here would
    # silently miss the existing staff account and fall through to creating a
    # brand new "student" account for the same person instead.
    user = db.query(User).filter(func.lower(User.email) == email.lower()).first()
    if user is None:
        user = User(
            email=email,
            hashed_password=None,
            full_name=full_name,
            role="student",
            google_id=google_sub,
            # Google's own ID token already asserted email_verified above - no
            # separate confirmation email needed for an account created this way.
            is_verified=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    elif user.google_id is None:
        # First Google sign-in for an account that previously only had a password.
        # Google's ID token just proved this caller owns the mailbox, which also
        # satisfies email verification for an account that registered locally and
        # never clicked its confirmation link.
        if not user.is_verified and user.role.lower() == "student":
            # The password on an UNVERIFIED account was set by whoever typed it at
            # signup, who may not own this mailbox. Now that Google proved the real
            # owner, discard that password (random replacement) and revoke any
            # session made with it; the owner can use Google or "forgot password".
            random_password = secrets.token_urlsafe(32)
            try:
                if user.supabase_uid:
                    update_supabase_user_password(user.supabase_uid, random_password)
                else:
                    user.hashed_password = hash_password(random_password)
            except Exception as e:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Could not secure the account (auth service error): {str(e)}"
                )
            user.token_version = (user.token_version or 0) + 1
        user.google_id = google_sub
        user.is_verified = True
        db.commit()
        db.refresh(user)
    elif user.google_id != google_sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This email is linked to a different Google account.",
        )

    # Link (or create) a matching Supabase auth user for identity consistency - no
    # password is set here, Google's own ID token is the credential. Best-effort:
    # a failure here shouldn't block sign-in, since our own JWT is still what
    # authorizes every subsequent request.
    #
    # This used to run synchronously, right here, before the JWT was returned -
    # up to two blocking HTTP round-trips to Supabase's Admin API (each with a 15s
    # timeout: find_supabase_user_by_email, then create_user if not found), on the
    # critical path of every Google sign-in for an account not yet linked. That is
    # exactly "why Google sign-in is slow": the user had already been authenticated
    # by Google's own id_token a moment earlier, but sat waiting on a side-effect
    # that only exists for internal identity-consistency bookkeeping. Dispatched to
    # a background thread instead (same pattern as the staff-credentials email
    # in staff.py) - the response returns the instant our own JWT is minted, and this
    # finishes linking a second or two later, invisibly.
    if supabase_auth_configured() and not user.supabase_uid:
        threading.Thread(target=_link_supabase_user_background, args=(user.id, email, full_name), daemon=True).start()

    ensure_account_active(user)

    # Google's own ID token only proves the person controls that Google account -
    # it says nothing about whether THIS caller also knows the TOTP secret/backup
    # codes this account additionally protected itself with. Without this check, a
    # 2FA-enabled account (set up specifically to require a second factor) could be
    # fully signed into just by linking/using Google, silently bypassing the second
    # factor entirely. Same pending-token handshake as password login.
    if user.is_2fa_enabled:
        return TwoFactorRequiredResponse(temp_token=create_two_factor_pending_token(user.id))

    return _issue_tokens_for_user(user)
