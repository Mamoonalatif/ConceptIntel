"""Accounts and authentication: users, password-reset / email-verification tokens and teacher-role requests."""
from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, Text, Boolean, func
from sqlalchemy.orm import relationship
from app.database.connection import Base

class User(Base):
    """Every account (student, teacher or admin): credentials link, role flags, 2FA state and token version."""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    # Nullable because Google-only accounts (see auth/routes.py google_login) have no password.
    hashed_password = Column(String, nullable=True)
    full_name = Column(String, nullable=False)
    role = Column(String, nullable=False)  # "teacher", "student", or "admin" - the base
    # identity, and it never changes on promotion (see the two flags below). A course/
    # program coordinator is still a teacher first - these are ADDITIONAL authorities
    # layered on top, not a replacement role. Getting this wrong once meant a promoted
    # teacher lost the ability to upload files or run their own courses.
    is_program_coordinator = Column(Boolean, default=False, nullable=False)
    is_course_coordinator = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    # True for every account whose email address has actually been proven reachable
    # by its owner: a Google sign-in (Google already checked email_verified on its
    # ID token) or an admin-provisioned staff account (the admin vouches for it).
    # False for a fresh self-registered student until they click the link from
    # send_verification_email - see auth/routes.py register()/verify_email(). Note
    # this is separate from the MX/deliverability check on the email address itself
    # (auth/schemas.py validate_deliverable_email): that only proves the DOMAIN can
    # receive mail, not that THIS caller controls the specific mailbox.
    is_verified = Column(Boolean, default=False, nullable=False)
    # Google account identifier ("sub" claim), set the first time a user signs in with Google.
    google_id = Column(String, unique=True, index=True, nullable=True)
    # Bridge to Supabase Auth's auth.users.id (UUID) - set once a user authenticates
    # through Supabase Auth (email/password or Google via Supabase). This table's own
    # integer id stays the source of truth for every foreign key in the app (courses,
    # enrollments, uploaded_files, etc.) - only this column changes to support Supabase
    # Auth, avoiding an integer -> UUID migration across the whole schema.
    supabase_uid = Column(String, unique=True, index=True, nullable=True)
    # Only meaningful for students; used for the optional semester-match enrollment check
    # (see enrollment/services.py). Nullable because teachers/admins don't have one and
    # older student rows may predate this field.
    current_semester = Column(Integer, nullable=True)
    # Storage reference for the user's profile photo (local disk path, "s3://..." or
    # "supabase://..." - same private-storage convention as UploadedFile.file_url, see
    # app/upload/services.py). NOT a directly-loadable URL - the frontend fetches the
    # actual bytes through GET /auth/users/{id}/avatar (see auth/routes.py), same
    # pattern as course material attachments.
    avatar_url = Column(Text, nullable=True)  # TEXT: base64 data URLs exceed VARCHAR limits (scripts/add_avatar_column.py)

    # --- Two-factor authentication (TOTP, RFC 6238) ---
    # Set as soon as /auth/2fa/setup is called, but 2FA only actually gates login
    # once is_2fa_enabled is True (see /auth/2fa/enable) - a user who starts setup
    # and never confirms it with a valid code never has login behavior changed.
    totp_secret = Column(String, nullable=True)
    is_2fa_enabled = Column(Boolean, default=False, nullable=False)
    # JSON list of sha256 hashes of one-time backup codes (same "never store the raw
    # value" convention as PasswordResetToken.token_hash) - each one lets the user
    # back into their account if they lose their authenticator device. Consumed
    # (removed from the list) on use.
    backup_codes_json = Column(Text, nullable=True)

    # Every access/refresh token minted for this user carries this value as a "tv"
    # claim (see auth/utils.py); get_current_user and /auth/refresh both reject a
    # token whose tv doesn't match the CURRENT value here. Refresh tokens are
    # otherwise stateless JWTs with no server-side record, so bumping this is the
    # only way to revoke every outstanding session for an account on demand -
    # incremented on password change/reset (a credential-compromise response) and
    # by POST /auth/logout-all.
    token_version = Column(Integer, default=0, nullable=False)

    # Relationships
    courses_taught = relationship("Course", back_populates="teacher", cascade="all, delete-orphan")
    enrollments = relationship("Enrollment", back_populates="student", cascade="all, delete-orphan")
    uploaded_files = relationship("UploadedFile", back_populates="teacher", cascade="all, delete-orphan")
    notifications = relationship("Notification", back_populates="user", cascade="all, delete-orphan")

class PasswordResetToken(Base):
    """A one-time "forgot password" link. Only the sha256 hash of the raw token is
    stored - same reasoning as never storing a plaintext password - so a database
    read alone can't be used to reset someone's account. The raw token only ever
    exists in the emailed link and briefly in memory server-side.

    A brand-new table rather than columns on User: this project has no Alembic (see
    app/main.py, Base.metadata.create_all() never alters an existing table), and a
    new table IS something create_all() can add on its own, unlike a new column."""
    __tablename__ = "password_reset_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String, nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)

class EmailVerificationToken(Base):
    """A one-time "confirm your email" link, same storage convention as
    PasswordResetToken (only the sha256 hash is persisted - the raw token only ever
    exists in the emailed link and briefly in memory server-side)."""
    __tablename__ = "email_verification_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String, nullable=False, index=True)
    # sha256 of "<user_id>:<6-digit code>" - the typed alternative to the emailed
    # link, for people who read the email on another device. `attempts` caps guesses.
    code_hash = Column(String, nullable=True)
    attempts = Column(Integer, nullable=False, server_default="0", default=0)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)

class TeacherRequest(Base):
    """A prospective teacher's request for an account, reviewed by an admin."""
    __tablename__ = "teacher_requests"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, index=True, nullable=False)
    full_name = Column(String, nullable=False)
    reason = Column(Text, nullable=True)
    status = Column(String, default="pending")  # "pending", "approved", "rejected"
    created_at = Column(DateTime, server_default=func.now())
