"""Sessions and tokens: password login, token refresh, logout-all and "who am I".

Endpoints (mounted under /api/auth):
- POST /login      - email/password login; returns tokens, or a 2FA-pending token if 2FA is on.
- GET  /me         - profile of the currently authenticated user.
- POST /refresh    - exchange a refresh token for a fresh access token.
- POST /logout-all - revoke every issued token for this account (bumps token_version).

`_issue_tokens_for_user` is also used by the 2FA and Google sign-in modules.
"""
from typing import Union

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.routes.common import (
    AUTH_RATE_WINDOW_SECONDS, LOGIN_LIMIT_PER_EMAIL, LOGIN_LIMIT_PER_IP,
    _client_ip, ensure_account_usable, verify_account_password,
)
from app.auth.routes.dependencies import get_current_user
from app.auth.schemas import (
    RefreshRequest, RefreshResponse, Token, TwoFactorRequiredResponse, UserLogin, UserResponse,
)
from app.auth.utils import (
    create_access_token, create_refresh_token, create_two_factor_pending_token, decode_access_token,
)
from app.core.rate_limit import enforce_rate_limit
from app.database.connection import get_db
from app.database.models import User

router = APIRouter()


def _issue_tokens_for_user(user: User) -> dict:
    """Build the login response: a fresh access + refresh JWT pair plus the user profile."""
    token_data = {
        "sub": user.email,
        "role": user.role,
        "user_id": user.id,
        # See User.token_version - lets every token minted for this login be
        # revoked later (password change/reset, POST /auth/logout-all) without
        # a server-side token/session table.
        "tv": user.token_version,
    }
    access_token = create_access_token(token_data)
    refresh_token = create_refresh_token(token_data)

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "role": user.role,
        "full_name": user.full_name,
        "user": UserResponse.model_validate(user),
    }


# UI→API: AuthContext.tsx · login() → authService.login
@router.post("/login", response_model=Union[Token, TwoFactorRequiredResponse])
def login(credentials: UserLogin, request: Request, db: Session = Depends(get_db)):
    """Email/password login. Checks the password (Supabase or legacy bcrypt), then
    active/verified status, and either returns tokens or a 2FA-pending token."""
    enforce_rate_limit("login-email", credentials.email.strip().lower(), LOGIN_LIMIT_PER_EMAIL, AUTH_RATE_WINDOW_SECONDS)
    enforce_rate_limit("login-ip", _client_ip(request), LOGIN_LIMIT_PER_IP, AUTH_RATE_WINDOW_SECONDS)
    user = db.query(User).filter(User.email == credentials.email).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Accounts linked to Supabase Auth (the norm going forward) are verified there;
    # legacy accounts created before this migration (no supabase_uid yet) still fall
    # back to the local bcrypt hash they were created with.
    password_ok = verify_account_password(user, credentials.email, credentials.password)

    if not password_ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    ensure_account_usable(user)

    # Password alone is not enough for a 2FA-enabled account: return a short-lived
    # pending token instead of real access/refresh tokens, and make the frontend
    # collect a code via POST /auth/2fa/verify-login before this login actually
    # completes.
    if user.is_2fa_enabled:
        return TwoFactorRequiredResponse(temp_token=create_two_factor_pending_token(user.id))

    return _issue_tokens_for_user(user)


# UI→API: AuthContext.tsx · completeSignIn() → authService.getMe
# UI→API: AuthContext.tsx · initAuth() → authService.getMe
# UI→API: AuthContext.tsx · refreshUser() → authService.getMe
@router.get("/me", response_model=UserResponse)
def read_current_user(current_user: User = Depends(get_current_user)):
    """Return the profile of the currently authenticated user (GET /auth/me)."""
    return current_user


@router.post("/refresh", response_model=RefreshResponse)
def refresh_access_token(payload: RefreshRequest, db: Session = Depends(get_db)):
    """Exchanges a refresh token (issued alongside the access token at login) for a
    fresh access token, so a session can outlive ACCESS_TOKEN_EXPIRE_MINUTES without
    the user having to type their password in again. The refresh token itself is
    NOT rotated - it stays valid until its own REFRESH_TOKEN_EXPIRE_DAYS expiry."""
    decoded = decode_access_token(payload.refresh_token)
    if decoded is None or decoded.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = db.query(User).filter(User.id == decoded.get("user_id")).first()
    if (
        user is None
        or not user.is_active
        or decoded.get("tv", 0) != user.token_version
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = create_access_token({"sub": user.email, "role": user.role, "user_id": user.id, "tv": user.token_version})
    return {"access_token": access_token, "token_type": "bearer"}


@router.post("/logout-all")
def logout_all(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Revokes every access/refresh token issued for this account so far - including
    the one used to call this endpoint - by bumping token_version (see
    User.token_version). The frontend should treat a 401 right after calling this
    as expected and clear its own stored tokens."""
    current_user.token_version += 1
    db.commit()
    return {"message": "You have been signed out of every device/session."}
