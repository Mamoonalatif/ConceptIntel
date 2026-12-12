"""Authentication / authorization dependencies for FastAPI routes (no endpoints).

Other routers import these (via `app.auth.routes`) to protect their own endpoints:
- `get_current_user`: resolves the JWT access token to an active, verified `User`.
- `get_current_teacher` / `get_current_student` / `get_current_admin`: single-role guards.
- `get_current_program_coordinator` -> `ProgramScope`, `get_current_course_coordinator` ->
  `CourseScope`: coordinator guards that also resolve what the coordinator may act on
  (`resolve_program_ids`, `resolve_catalog_ids`; None means unrestricted/admin).
- `get_current_course_manager`: admin / program coordinator / course coordinator.
"""
import time
from dataclasses import dataclass
from typing import Optional, Set

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import event, inspect as sa_inspect
from sqlalchemy.orm import Session, make_transient_to_detached

from app.auth.routes.common import ensure_account_usable
from app.auth.utils import decode_access_token
from app.database.connection import get_db
from app.database.models import (
    User, Course, CourseCoordinatorAssignment, ProgramCoordinatorAssignment,
)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

# Every authenticated request used to spend one database round trip (~70-110 ms against the remote
# database) just loading the User row. Cache the row's column values briefly and re-attach a copy
# to the request's session without querying. Staleness is bounded two ways: an entry is dropped the
# moment this process flushes a change to that User, and expires after USER_CACHE_TTL seconds
# (covers a change made by another process or a bulk UPDATE).
USER_CACHE_TTL = 15.0
_USER_CACHE: dict = {}


def _cached_user(db: Session, user_id: int) -> Optional[User]:
    hit = _USER_CACHE.get(user_id)
    if not hit or time.monotonic() - hit[0] > USER_CACHE_TTL:
        return None
    try:
        user = User(**hit[1])
        make_transient_to_detached(user)
        return db.merge(user, load=False)
    except Exception:  # noqa: BLE001 - any problem: fall back to a normal query
        _USER_CACHE.pop(user_id, None)
        return None


def _remember_user(user: User) -> None:
    try:
        cols = {a.key: getattr(user, a.key) for a in sa_inspect(User).column_attrs}
        _USER_CACHE[user.id] = (time.monotonic(), cols)
    except Exception:  # noqa: BLE001
        _USER_CACHE.pop(getattr(user, "id", None), None)


@event.listens_for(Session, "before_flush")
def _invalidate_changed_users(session, flush_context, instances):
    for obj in list(session.dirty) + list(session.deleted) + list(session.new):
        if isinstance(obj, User) and getattr(obj, "id", None) is not None:
            _USER_CACHE.pop(obj.id, None)


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    """FastAPI dependency to retrieve the currently logged-in user from the JWT."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    payload = decode_access_token(token)
    if payload is None:
        raise credentials_exception

    # Only access tokens authenticate API calls - a long-lived refresh token (or a
    # 2FA-pending token) must not be usable as one. Access tokens carry no "type".
    if payload.get("type") is not None:
        raise credentials_exception

    email: str = payload.get("sub")
    user_id: int = payload.get("user_id")

    if email is None or user_id is None:
        raise credentials_exception

    user = _cached_user(db, user_id)
    if user is None:
        user = db.query(User).filter(User.id == user_id).first()
        if user is not None:
            _remember_user(user)
    if user is None:
        raise credentials_exception
    # A token minted before the account's token_version was last bumped (password
    # change/reset, POST /auth/logout-all) is treated as revoked, even though the
    # JWT signature itself is still valid and unexpired - see User.token_version.
    if payload.get("tv", 0) != user.token_version:
        raise credentials_exception
    ensure_account_usable(user)
    return user


def _require_role(user: User, role: str, label: str) -> User:
    """Return `user` if their role matches `role` (case-insensitive), else raise the 403."""
    if user.role.lower() != role:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Operation forbidden: {label} role required."
        )
    return user


def get_current_teacher(current_user: User = Depends(get_current_user)) -> User:
    """Dependency that requires the user to have the 'teacher' role."""
    return _require_role(current_user, "teacher", "Teacher")


def get_current_student(current_user: User = Depends(get_current_user)) -> User:
    """Dependency that requires the user to have the 'student' role."""
    return _require_role(current_user, "student", "Student")


def get_current_admin(current_user: User = Depends(get_current_user)) -> User:
    """Dependency that requires the user to have the 'admin' role."""
    return _require_role(current_user, "admin", "Admin")


@dataclass
class ProgramScope:
    """Wraps a Program Coordinator (or admin) request with the set of Program ids they
    may act on. program_ids is None for an admin - meaning unrestricted/every program -
    and a (possibly empty) set for a program_coordinator, resolved from
    ProgramCoordinatorAssignment."""
    user: User
    program_ids: Optional[Set[int]]


@dataclass
class CourseScope:
    """Wraps a Course Coordinator (or admin) request with the set of catalog
    SUBJECT ids they may act on (not specific course sections - see
    CourseCoordinatorAssignment for why). catalog_ids is None for an admin -
    meaning unrestricted/every subject - and a (possibly empty) set otherwise,
    resolved from CourseCoordinatorAssignment."""
    user: User
    catalog_ids: Optional[Set[int]]


def resolve_program_ids(db: Session, user: User) -> Optional[Set[int]]:
    """None means unrestricted (admin). Otherwise the set of Program ids this user is
    assigned to via ProgramCoordinatorAssignment (possibly empty)."""
    if user.role.lower() == "admin":
        return None
    rows = db.query(ProgramCoordinatorAssignment.program_id).filter(
        ProgramCoordinatorAssignment.user_id == user.id
    ).all()
    return {row[0] for row in rows}


def resolve_catalog_ids(db: Session, user: User) -> Optional[Set[int]]:
    """None means unrestricted (admin). Otherwise the set of catalog SUBJECT ids
    this user is scoped to as Course Coordinator - the union of directly-assigned
    catalog rows (current model, assign_course_coordinator) and any legacy
    section-level rows (change_staff_role's older exclusive-role path, which
    predates catalog-based scoping and still records a course_id instead)."""
    if user.role.lower() == "admin":
        return None
    direct = {
        row[0] for row in db.query(CourseCoordinatorAssignment.catalog_id)
        .filter(CourseCoordinatorAssignment.user_id == user.id, CourseCoordinatorAssignment.catalog_id.isnot(None))
        .all()
    }
    via_legacy_course = {
        row[0] for row in db.query(Course.catalog_id)
        .join(CourseCoordinatorAssignment, CourseCoordinatorAssignment.course_id == Course.id)
        .filter(CourseCoordinatorAssignment.user_id == user.id, Course.catalog_id.isnot(None))
        .all()
    }
    return direct | via_legacy_course


def _is_program_coordinator(user: User) -> bool:
    """A user counts as Program Coordinator either via the role-based/scoped system
    (role == "program_coordinator", see StaffRoleUpdate/change_staff_role) or via the
    simpler additive authority flag (is_program_coordinator, see
    StaffAuthoritiesUpdate/update_staff_authorities) - the codebase grew both
    mechanisms and neither should silently stop working for accounts promoted through
    the other one."""
    return user.role.lower() == "program_coordinator" or bool(user.is_program_coordinator)


def _is_course_coordinator(user: User) -> bool:
    """See _is_program_coordinator - same dual role-flag compatibility for Course
    Coordinator."""
    return user.role.lower() == "course_coordinator" or bool(user.is_course_coordinator)


def get_current_program_coordinator(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> ProgramScope:
    """Program Coordinator duties: catalog CRUD, prerequisite mapping, course deletion,
    assigning Course Coordinators. Admin retains every course-management power too, so
    it's accepted alongside the dedicated role rather than replacing it - admin gets
    program_ids=None (unrestricted)."""
    if current_user.role.lower() != "admin" and not _is_program_coordinator(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operation forbidden: Program Coordinator authority required."
        )
    return ProgramScope(user=current_user, program_ids=resolve_program_ids(db, current_user))


def get_current_course_coordinator(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> CourseScope:
    """Course Coordinator duties: approve/reject a course's concept graph, update
    course info. Admin retains this power too - admin gets catalog_ids=None
    (unrestricted)."""
    if current_user.role.lower() != "admin" and not _is_course_coordinator(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operation forbidden: Course Coordinator authority required."
        )
    return CourseScope(user=current_user, catalog_ids=resolve_catalog_ids(db, current_user))


def get_current_course_manager(current_user: User = Depends(get_current_user)) -> User:
    """Any role/authority that may update course info (admin / program coordinator /
    course coordinator, by role or by flag - see _is_program_coordinator /
    _is_course_coordinator). The route handler itself restricts catalog/prerequisite
    changes to admin/program_coordinator only."""
    if (
        current_user.role.lower() != "admin"
        and not _is_program_coordinator(current_user)
        and not _is_course_coordinator(current_user)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operation forbidden."
        )
    return current_user
