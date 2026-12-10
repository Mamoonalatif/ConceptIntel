"""Self-registration and email verification.

Endpoints (mounted under /api/auth):
- POST /register             - self-register a new student account and send a verification email.
- POST /verify-email         - complete verification from the emailed link token.
- POST /verify-email-code    - complete verification with the typed 6-digit code.
- POST /resend-verification  - issue and email a fresh verification link/code.
"""
import secrets
import threading
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.routes.common import (
    REGISTER_LIMIT_PER_IP, _client_ip, frontend_base_url, hash_token, supabase_auth_configured,
)
from app.auth.schemas import (
    ResendVerificationRequest, UserCreate, UserResponse, VerifyEmailCodeRequest, VerifyEmailRequest,
)
from app.auth.utils import hash_password
from app.core.rate_limit import enforce_rate_limit
from app.database.connection import get_db
from app.database.models import EmailVerificationToken, User
from app.email_service import send_verification_email
from app.supabase_auth import create_supabase_user, update_supabase_user_password

router = APIRouter()

VERIFICATION_TOKEN_TTL = timedelta(hours=24)
MAX_VERIFICATION_CODE_ATTEMPTS = 5

# Same store-only-the-hash convention as password-reset tokens (see common.hash_token).
_hash_verification_token = hash_token


def _send_verification_email(db: Session, user: User) -> None:
    """Issues a fresh verification token and emails the confirmation link. Used by
    both register() and resend_verification() below. The token is created and
    committed synchronously (so it exists the instant this returns), but the actual
    SMTP send is dispatched to a background thread - same reasoning as
    _create_staff_account's credentials email: Gmail SMTP can hang, and there is no
    reason a slow/failed send should turn a successful registration into a timed-out
    request. Best-effort either way: if email delivery isn't configured, the account
    is simply left unverified until resend_verification/an admin intervenes."""
    raw_token = secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(10**6):06d}"
    db.add(EmailVerificationToken(
        user_id=user.id,
        token_hash=_hash_verification_token(raw_token),
        code_hash=_hash_verification_token(f"{user.id}:{code}"),
        expires_at=datetime.utcnow() + VERIFICATION_TOKEN_TTL,
    ))
    db.commit()

    verify_link = f"{frontend_base_url()}/verify-email?token={raw_token}"
    threading.Thread(
        target=send_verification_email,
        args=(user.email, user.full_name, verify_link, code),
        daemon=True,
    ).start()


# UI→API: AuthContext.tsx · register() → authService.register
@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register(user_in: UserCreate, request: Request, db: Session = Depends(get_db)):
    """Self-register a new student: reject duplicate emails, create the account
    (in Supabase Auth when configured), then email a verification link/code."""
    enforce_rate_limit("register-ip", _client_ip(request), REGISTER_LIMIT_PER_IP, 60 * 60)
    # Check if user already exists
    existing_user = db.query(User).filter(User.email == user_in.email).first()
    if existing_user:
        # An earlier signup that never verified its email (typo, someone else's
        # address, abandoned) must not lock the address out forever. Since the
        # verification email goes to the mailbox owner, let a new signup take over
        # the unverified student row: refresh name/password and re-send the email.
        # Verified, inactive or non-student accounts are still rejected.
        if (
            existing_user.is_verified
            or not existing_user.is_active
            or existing_user.role.lower() != "student"
            or user_in.role.lower() != "student"
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered"
            )
        try:
            if existing_user.supabase_uid:
                update_supabase_user_password(existing_user.supabase_uid, user_in.password)
            else:
                existing_user.hashed_password = hash_password(user_in.password)
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Could not create account (auth service error): {str(e)}"
            )
        existing_user.full_name = user_in.full_name
        existing_user.token_version = (existing_user.token_version or 0) + 1
        db.commit()
        db.refresh(existing_user)
        _send_verification_email(db, existing_user)
        return existing_user

    # Public self-registration is student-only. Teacher accounts are provisioned by an
    # admin (POST /auth/admin/teachers) or via an approved teacher request; admin accounts
    # are never created through a public endpoint (see backend/scripts/create_admin.py).
    role_lower = user_in.role.lower()
    if role_lower != "student":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Self-registration is only available for the 'student' role."
        )

    # Password is now owned by Supabase Auth, not stored/verified locally - create
    # the Supabase auth user first so we never end up with a local account that has
    # no way to authenticate (if this fails, nothing local has been created yet).
    supabase_uid = None
    if supabase_auth_configured():
        try:
            supabase_uid = create_supabase_user(user_in.email, user_in.password)
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Could not create account (auth service error): {str(e)}"
            )

    new_user = User(
        email=user_in.email,
        # Legacy fallback only - if Supabase Auth isn't configured, keep the old
        # local bcrypt behavior so the app still works without it.
        hashed_password=None if supabase_uid else hash_password(user_in.password),
        full_name=user_in.full_name,
        role=role_lower,
        supabase_uid=supabase_uid,
        # is_verified defaults to False (see User model) - the address passed
        # validate_deliverable_email (its DOMAIN can receive mail) but nobody has
        # proven THIS caller owns the mailbox yet. _send_verification_email below
        # does that. Login is gated on this - see login().
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    _send_verification_email(db, new_user)
    return new_user


# UI→API: VerifyEmail.tsx · "Enter your verification code" button (submitCode) → authService.verifyEmail
@router.post("/verify-email")
def verify_email(payload: VerifyEmailRequest, db: Session = Depends(get_db)):
    """Completes email verification from the link sent at registration. Same
    single-use, time-limited token pattern as reset_password above."""
    token_hash = _hash_verification_token(payload.token)
    verification_token = (
        db.query(EmailVerificationToken)
        .filter(EmailVerificationToken.token_hash == token_hash)
        .order_by(EmailVerificationToken.id.desc())
        .first()
    )
    if (
        not verification_token
        or verification_token.used_at is not None
        or verification_token.expires_at < datetime.utcnow()
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This verification link is invalid or has expired. Request a new one.",
        )

    user = db.query(User).filter(User.id == verification_token.user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This verification link is invalid or has expired.")

    user.is_verified = True
    verification_token.used_at = datetime.utcnow()
    db.commit()

    return {"message": "Your email has been verified. You can now sign in."}


# UI→API: VerifyEmail.tsx · "Enter your verification code" button (submitCode) → authService.verifyEmailCode
@router.post("/verify-email-code")
def verify_email_code(payload: VerifyEmailCodeRequest, db: Session = Depends(get_db)):
    """Typed-code alternative to the emailed link. Only the user's newest unused
    token counts, and it dies after MAX_VERIFICATION_CODE_ATTEMPTS wrong guesses
    (a 6-digit code is otherwise brute-forceable)."""
    invalid = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="That code is invalid or has expired. Request a new one.",
    )
    user = db.query(User).filter(func.lower(User.email) == payload.email.lower()).first()
    if not user:
        raise invalid
    record = (
        db.query(EmailVerificationToken)
        .filter(EmailVerificationToken.user_id == user.id, EmailVerificationToken.used_at.is_(None))
        .order_by(EmailVerificationToken.id.desc())
        .first()
    )
    if (
        not record or not record.code_hash
        or record.expires_at < datetime.utcnow()
        or (record.attempts or 0) >= MAX_VERIFICATION_CODE_ATTEMPTS
    ):
        raise invalid
    if not secrets.compare_digest(record.code_hash, _hash_verification_token(f"{user.id}:{payload.code.strip()}")):
        record.attempts = (record.attempts or 0) + 1
        db.commit()
        raise invalid

    user.is_verified = True
    record.used_at = datetime.utcnow()
    db.commit()
    return {"message": "Your email has been verified. You can now sign in."}


# UI→API: Login.tsx · "State" button (handleResendVerification) → authService.resendVerification
# UI→API: VerifyEmail.tsx · "State" button (resend) → authService.resendVerification
@router.post("/resend-verification")
def resend_verification(payload: ResendVerificationRequest, db: Session = Depends(get_db)):
    """Same generic-response convention as forgot_password - doesn't reveal whether
    the address belongs to an account, or whether that account is already verified."""
    generic_response = {"message": "If an account exists for that email and isn't verified yet, a new verification link has been sent."}
    user = db.query(User).filter(func.lower(User.email) == payload.email.lower()).first()
    if not user or user.is_verified or not user.is_active:
        return generic_response

    _send_verification_email(db, user)
    return generic_response
