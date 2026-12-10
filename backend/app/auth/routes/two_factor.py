"""Two-factor authentication (TOTP + backup codes).

Endpoints (mounted under /api/auth):
- POST /2fa/verify-login - finish a 2FA login: temp_token + code -> access/refresh tokens.
- GET  /2fa/status       - whether the signed-in user has 2FA enabled.
- POST /2fa/setup        - generate a pending TOTP secret and QR code (does not enable 2FA).
- POST /2fa/enable       - confirm a code, turn 2FA on, return one-time backup codes.
- POST /2fa/disable      - turn 2FA off after re-proving password or code.
"""
import base64
import io

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.routes.common import (
    AUTH_RATE_WINDOW_SECONDS, TWO_FA_LIMIT_PER_IP, _client_ip, verify_account_password,
)
from app.auth.routes.dependencies import get_current_user
from app.auth.routes.session import _issue_tokens_for_user
from app.auth.schemas import (
    Token, TwoFactorDisableRequest, TwoFactorEnableRequest, TwoFactorEnableResponse,
    TwoFactorLoginVerify, TwoFactorSetupResponse, TwoFactorStatusResponse,
)
from app.auth.utils import (
    consume_backup_code, decode_access_token, generate_backup_codes, generate_totp_secret,
    get_totp_uri, verify_totp_code,
)
from app.core.rate_limit import enforce_rate_limit
from app.database.connection import get_db
from app.database.models import User

router = APIRouter()


# UI→API: AuthContext.tsx · verifyTwoFactor() → authService.verifyTwoFactorLogin
@router.post("/2fa/verify-login", response_model=Token)
def two_factor_verify_login(payload: TwoFactorLoginVerify, request: Request, db: Session = Depends(get_db)):
    """Completes a login for a 2FA-enabled account - exchanges the temp_token from
    /auth/login's TwoFactorRequiredResponse plus a code for real access/refresh
    tokens, the same shape a normal /auth/login returns."""
    enforce_rate_limit("2fa-ip", _client_ip(request), TWO_FA_LIMIT_PER_IP, AUTH_RATE_WINDOW_SECONDS)
    decoded = decode_access_token(payload.temp_token)
    if decoded is None or decoded.get("type") != "2fa_pending":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This sign-in attempt has expired. Please sign in again.",
        )

    user = db.query(User).filter(User.id == decoded.get("user_id")).first()
    if user is None or not user.is_active or not user.is_2fa_enabled:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This sign-in attempt has expired. Please sign in again.",
        )

    if verify_totp_code(user.totp_secret, payload.code):
        return _issue_tokens_for_user(user)

    remaining = consume_backup_code(user.backup_codes_json, payload.code)
    if remaining is not None:
        user.backup_codes_json = remaining
        db.commit()
        return _issue_tokens_for_user(user)

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid authentication code.")


# UI→API: SettingsPage.tsx · (module level)() → authService.twoFactorStatus
@router.get("/2fa/status", response_model=TwoFactorStatusResponse)
def two_factor_status(current_user: User = Depends(get_current_user)):
    """Tell the frontend whether the signed-in user has 2FA turned on."""
    return TwoFactorStatusResponse(is_2fa_enabled=current_user.is_2fa_enabled)


# UI→API: TwoFactorSetupModal.tsx · (module level)() → authService.twoFactorSetup
@router.post("/2fa/setup", response_model=TwoFactorSetupResponse)
def two_factor_setup(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Starts (or restarts) 2FA setup: generates a fresh pending TOTP secret and
    returns a scannable QR code. 2FA is NOT enabled by this call alone - the user
    must prove they can generate a valid code with POST /auth/2fa/enable first, so
    an account is never locked behind a code nobody can actually produce (e.g. the
    QR code was never scanned, or scanned into the wrong app)."""
    if current_user.is_2fa_enabled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Two-factor authentication is already enabled.")

    secret = generate_totp_secret()
    current_user.totp_secret = secret
    db.commit()

    uri = get_totp_uri(secret, current_user.email)
    qr_img = qrcode.make(uri)
    buf = io.BytesIO()
    qr_img.save(buf, format="PNG")
    qr_base64 = base64.b64encode(buf.getvalue()).decode("ascii")

    return TwoFactorSetupResponse(secret=secret, otpauth_uri=uri, qr_code_base64=qr_base64)


# UI→API: TwoFactorSetupModal.tsx · "Code" button (handleVerify) → authService.twoFactorEnable
@router.post("/2fa/enable", response_model=TwoFactorEnableResponse)
def two_factor_enable(
    payload: TwoFactorEnableRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Confirms setup (see two_factor_setup) and actually turns 2FA on. Returns a
    fresh set of backup codes - shown to the user exactly once, here."""
    if current_user.is_2fa_enabled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Two-factor authentication is already enabled.")
    if not current_user.totp_secret:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Start setup first with POST /auth/2fa/setup.")
    if not verify_totp_code(current_user.totp_secret, payload.code):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid authentication code. Check your authenticator app and try again.")

    raw_codes, hashed_json = generate_backup_codes()
    current_user.is_2fa_enabled = True
    current_user.backup_codes_json = hashed_json
    db.commit()

    return TwoFactorEnableResponse(backup_codes=raw_codes)


# UI→API: TwoFactorSetupModal.tsx · "Code" button (handleSubmit) → authService.twoFactorDisable
@router.post("/2fa/disable")
def two_factor_disable(
    payload: TwoFactorDisableRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Turns 2FA off. Requires re-proving control of the account - either the
    current password or a currently-valid code - so a hijacked, still-logged-in
    session token alone can't strip 2FA protection off an account."""
    if not current_user.is_2fa_enabled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Two-factor authentication is not enabled.")

    verified = False
    if payload.code:
        verified = verify_totp_code(current_user.totp_secret, payload.code) or (
            consume_backup_code(current_user.backup_codes_json, payload.code) is not None
        )
    elif payload.password:
        verified = verify_account_password(current_user, current_user.email, payload.password)

    if not verified:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Could not verify your password or authentication code.")

    current_user.is_2fa_enabled = False
    current_user.totp_secret = None
    current_user.backup_codes_json = None
    db.commit()

    return {"message": "Two-factor authentication has been disabled."}
