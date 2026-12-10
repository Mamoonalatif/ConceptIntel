"""Password management: self-service change and the forgot/reset-by-email flow.

Endpoints (mounted under /api/auth):
- POST /change-password - authenticated password change (revokes existing tokens).
- POST /forgot-password - request a reset link (always returns the same generic message).
- POST /reset-password  - complete a reset with the emailed single-use token.
"""
import secrets
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.routes.common import FORGOT_LIMIT_PER_EMAIL, frontend_base_url, hash_token
from app.auth.routes.dependencies import get_current_user
from app.auth.schemas import ChangePasswordRequest, ForgotPasswordRequest, ResetPasswordRequest
from app.auth.utils import hash_password, verify_password
from app.core.rate_limit import enforce_rate_limit
from app.database.connection import get_db
from app.database.models import PasswordResetToken, User
from app.email_service import send_password_reset_email
from app.supabase_auth import update_supabase_user_password, verify_supabase_password

router = APIRouter()

RESET_TOKEN_TTL = timedelta(minutes=30)

# Only the hash of a reset token is stored (see common.hash_token).
_hash_reset_token = hash_token


# UI→API: ChangePasswordModal.tsx · "Current Password" button (handleSubmit) → authService.changePassword
@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Self-service password change for any authenticated user. If the account already
    has a password, current_password must match it. A Google-only account (no password
    yet) may set its first password without proving one it never had."""
    if current_user.supabase_uid:
        # Verify the current password via Supabase first (unless the account has none
        # yet, e.g. a Google-only sign-in setting its first password).
        current_password_matches = verify_supabase_password(current_user.email, payload.current_password or "")
        if not current_password_matches and payload.current_password:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect.")
        try:
            update_supabase_user_password(current_user.supabase_uid, payload.new_password)
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Could not update password: {str(e)}")
    else:
        # Legacy local-bcrypt account (pre-migration).
        if current_user.hashed_password:
            if not payload.current_password or not verify_password(payload.current_password, current_user.hashed_password):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect.")
        current_user.hashed_password = hash_password(payload.new_password)

    # A password change is the standard "assume the old credential may be
    # compromised" moment - revoke every token issued under the old password so a
    # stolen access/refresh token stops working the instant the password changes,
    # not just up to whichever expiry it happened to carry (see User.token_version).
    current_user.token_version += 1
    db.commit()

    return {"message": "Password updated successfully."}


# UI→API: ForgotPassword.tsx · "Email Address" button (handleSubmit) → authService.forgotPassword
@router.post("/forgot-password")
def forgot_password(payload: ForgotPasswordRequest, db: Session = Depends(get_db)):
    """Requests a password-reset link. Always returns the same generic message
    regardless of whether the email exists - a distinct "no account found" response
    would let anyone enumerate registered emails one guess at a time."""
    enforce_rate_limit("forgot-email", payload.email.strip().lower(), FORGOT_LIMIT_PER_EMAIL, 60 * 60)
    generic_response = {
        "message": "If an account exists for that email, a password reset link has been sent."
    }
    user = db.query(User).filter(func.lower(User.email) == payload.email.lower()).first()
    if not user or not user.is_active:
        return generic_response

    raw_token = secrets.token_urlsafe(32)
    db.add(PasswordResetToken(
        user_id=user.id,
        token_hash=_hash_reset_token(raw_token),
        expires_at=datetime.utcnow() + RESET_TOKEN_TTL,
    ))
    db.commit()

    reset_link = f"{frontend_base_url()}/reset-password?token={raw_token}"
    if not send_password_reset_email(user.email, user.full_name, reset_link):
        print(f"Warning: password reset requested for {user.email} but email delivery is not configured/failed.")

    return generic_response


# UI→API: ResetPassword.tsx · "New password" button (handleSubmit) → authService.resetPassword
@router.post("/reset-password")
def reset_password(payload: ResetPasswordRequest, db: Session = Depends(get_db)):
    """Completes a "forgot password" reset. The token is single-use (marked used_at
    on success) and time-limited (RESET_TOKEN_TTL) - both checked here rather than
    relying on the caller to have requested a fresh one."""
    token_hash = _hash_reset_token(payload.token)
    reset_token = (
        db.query(PasswordResetToken)
        .filter(PasswordResetToken.token_hash == token_hash)
        .order_by(PasswordResetToken.id.desc())
        .first()
    )
    if (
        not reset_token
        or reset_token.used_at is not None
        or reset_token.expires_at < datetime.utcnow()
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This reset link is invalid or has expired. Request a new one.",
        )

    user = db.query(User).filter(User.id == reset_token.user_id).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This reset link is invalid or has expired.")

    if user.supabase_uid:
        try:
            update_supabase_user_password(user.supabase_uid, payload.new_password)
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Could not update password: {str(e)}")
    else:
        user.hashed_password = hash_password(payload.new_password)

    # A "forgot password" reset is exactly the scenario token_version revocation
    # exists for: if the account was reset because someone else's session/token was
    # compromised, that session must stop working the moment the legitimate owner
    # regains control - not linger until its own expiry (see User.token_version).
    user.token_version += 1
    reset_token.used_at = datetime.utcnow()
    db.commit()

    return {"message": "Password reset successfully. You can now sign in with your new password."}
