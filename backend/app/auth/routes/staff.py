"""Staff provisioning: teacher access requests, admin-created staff accounts, and
staff role / coordinator-scope management.

Endpoints (mounted under /api/auth):
- POST  /teacher-requests                          - public: request a teacher account.
- POST  /admin/teachers                            - admin: create a teacher with a temporary password.
- GET   /coordinator/eligible-users                - program coordinator: promotable teachers/course coordinators.
- GET   /admin/staff                               - admin: list promotable staff with assigned program/course.
- PATCH /admin/staff/{user_id}/role                - admin: change staff role and its program/course scope.
- GET   /admin/staff/{user_id}/scope               - admin: current program/course assignment ids.
- PATCH /admin/staff/{user_id}/authorities         - admin: grant/revoke coordinator authority flags.
- GET   /admin/teacher-requests                    - admin: list teacher requests (latest per email).
- POST  /admin/teacher-requests/{request_id}/approve - admin: approve a request, creating the account.
- POST  /admin/teacher-requests/{request_id}/reject  - admin: reject a request.
"""
import threading
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.auth.routes.common import get_user_or_404, supabase_auth_configured
from app.auth.routes.dependencies import (
    ProgramScope, get_current_admin, get_current_program_coordinator,
)
from app.auth.schemas import (
    AdminCreateTeacher, StaffAuthoritiesUpdate, StaffMemberResponse, StaffRoleUpdate,
    TeacherCredentialsResponse, TeacherRequestCreate, TeacherRequestResponse, UserResponse,
)
from app.auth.utils import generate_temporary_password, hash_password
from app.database.connection import get_db
from app.database.models import (
    Course, CourseCatalog, CourseCoordinatorAssignment, Program, ProgramCoordinatorAssignment,
    TeacherRequest, User,
)
from app.email_service import send_staff_credentials_email
from app.notifications.service import create_notification, notify_admins
from app.notifications.types import NotificationType
from app.supabase_auth import (
    create_supabase_user, find_supabase_user_by_email, update_supabase_user_password,
)

router = APIRouter()

PROMOTABLE_ROLES = ("teacher", "program_coordinator", "course_coordinator")


# --- Teacher provisioning: request access (public) ---

# UI→API: RequestTeacherAccess.tsx · "Full Name" button (handleSubmit) → authService.requestTeacherAccess
@router.post("/teacher-requests", response_model=TeacherRequestResponse, status_code=status.HTTP_201_CREATED)
def submit_teacher_request(request_in: TeacherRequestCreate, db: Session = Depends(get_db)):
    """Public endpoint for a prospective teacher to request an account."""
    existing_user = db.query(User).filter(User.email == request_in.email).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An account with this email already exists"
        )

    new_request = TeacherRequest(
        email=request_in.email,
        full_name=request_in.full_name,
        reason=request_in.reason,
        status="pending"
    )
    db.add(new_request)
    db.commit()
    db.refresh(new_request)

    try:
        # notify_admins already sends each admin an email in a background thread
        # (see notifications/service.py notify_many -> _dispatch_email_async) - a
        # second, synchronous send_notification_email loop used to run here too,
        # blocking this request on Gmail SMTP once per admin (measured ~14s with
        # just 2-3 admins) for emails that were about to be sent anyway.
        notify_admins(
            db, NotificationType.TEACHER_REQUEST_SUBMITTED,
            title="New teacher access request",
            message=f"{new_request.full_name} ({new_request.email}) requested a teacher account.",
            link="/admin",
        )
    except Exception as e:
        print(f"Warning: failed to notify admins of teacher request: {str(e)}")

    return new_request


# --- Admin: staff provisioning (teacher, program coordinator, course coordinator) ---

def _create_staff_account(db: Session, email: str, full_name: str, role: str) -> TeacherCredentialsResponse:
    """Admin-provisioned account with a generated temporary password. Used for every
    staff role admin creates directly (teacher, program coordinator, course coordinator) -
    there is no public self-registration path for any of these."""
    existing_user = db.query(User).filter(User.email == email).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )

    temp_password = generate_temporary_password()

    supabase_uid = None
    if supabase_auth_configured():
        try:
            supabase_uid = create_supabase_user(email, temp_password)
        except Exception as e:
            # Supabase Auth can already have a user for this email with no
            # matching row in our own `users` table - e.g. after a data reset
            # that only wiped this app's Postgres tables (Supabase Auth is a
            # separate store, untouched by that). Rather than failing outright,
            # reuse that orphaned Supabase account and reset its password so
            # provisioning still succeeds instead of requiring manual cleanup.
            if "email_exists" in str(e):
                supabase_uid = find_supabase_user_by_email(email)
                if supabase_uid:
                    update_supabase_user_password(supabase_uid, temp_password)
                else:
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail=f"Could not create account (auth service error): {str(e)}"
                    )
            else:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Could not create account (auth service error): {str(e)}"
                )

    new_user = User(
        email=email,
        hashed_password=None if supabase_uid else hash_password(temp_password),
        full_name=full_name,
        role=role,
        supabase_uid=supabase_uid,
        # Admin-provisioned, not self-registered - the admin already vouches for
        # this address (and it already passed validate_deliverable_email), so there
        # is no separate "prove you own this mailbox" step to gate login behind.
        is_verified=True,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    # Best-effort email delivery, genuinely so: the temporary password is still
    # returned in the response either way, so the admin can relay it manually if
    # email isn't configured or delivery fails. This used to call
    # send_staff_credentials_email directly and synchronously with no try/except -
    # a slow/failed SMTP send (Gmail SMTP can hang) would raise past this point and
    # fail the whole request with a 500, even though the account had already been
    # fully created and committed a moment earlier. Dispatched in a background
    # thread instead, same pattern as notifications/service.py's email dispatch.
    threading.Thread(
        target=send_staff_credentials_email,
        args=(new_user.email, new_user.full_name, role.replace("_", " ").title(), temp_password),
        daemon=True,
    ).start()

    return TeacherCredentialsResponse(
        id=new_user.id,
        email=new_user.email,
        full_name=new_user.full_name,
        role=new_user.role,
        temporary_password=temp_password,
    )


# UI→API: AdminDashboard.tsx · "Full Name" button (handleCreateTeacher) → adminService.createTeacher
@router.post("/admin/teachers", response_model=TeacherCredentialsResponse, status_code=status.HTTP_201_CREATED)
def admin_create_teacher(
    teacher_in: AdminCreateTeacher,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Admin directly creates a teacher account with a generated temporary password.
    There is no email service wired up, so the credentials are returned in the response
    for the admin to relay to the teacher out-of-band."""
    return _create_staff_account(db, teacher_in.email, teacher_in.full_name, "teacher")


# UI→API: ProgramCoordinatorDashboard.tsx · fetchStaffOptions() → adminService.listCoordinatorEligibleUsers
@router.get("/coordinator/eligible-users", response_model=List[UserResponse])
def list_coordinator_eligible_users(
    db: Session = Depends(get_db),
    current_user: ProgramScope = Depends(get_current_program_coordinator),
):
    """Teachers and existing course coordinators, for a (non-admin) Program
    Coordinator's course-coordinator picker. Unlike /admin/staff this isn't
    admin-gated - a Program Coordinator needs to pick a user to assign without
    going through admin, but should only see the same promotable pool, not every
    user on the platform."""
    return (
        db.query(User)
        .filter(User.role.in_(("teacher", "course_coordinator")))
        .order_by(User.full_name)
        .all()
    )


# UI→API: AdminDashboard.tsx · fetchStaff() → adminService.listStaffByAuthority
@router.get("/admin/staff", response_model=List[StaffMemberResponse])
def list_staff(
    role: Optional[str] = None,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """List teacher/program_coordinator/course_coordinator accounts, for the admin's
    'promote existing teacher' picker. Program/Course Coordinator accounts are never
    created fresh - they're always an existing teacher whose role was changed here,
    so they keep their existing login credentials (no new password to relay).

    Also surfaces each coordinator's assigned program/course name inline (two grouped
    queries, not N+1), so the admin UI doesn't need a separate scope-panel fetch just
    to see who's assigned where."""
    query = db.query(User).filter(User.role.in_(PROMOTABLE_ROLES))
    if role:
        if role not in PROMOTABLE_ROLES:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"role must be one of {PROMOTABLE_ROLES}")
        query = query.filter(User.role == role)
    users = query.order_by(User.full_name).all()

    user_ids = [u.id for u in users]
    program_names = dict(
        db.query(ProgramCoordinatorAssignment.user_id, Program.name)
        .join(Program, Program.id == ProgramCoordinatorAssignment.program_id)
        .filter(ProgramCoordinatorAssignment.user_id.in_(user_ids))
        .all()
    ) if user_ids else {}
    course_names = dict(
        db.query(CourseCoordinatorAssignment.user_id, Course.name)
        .join(Course, Course.id == CourseCoordinatorAssignment.course_id)
        .filter(CourseCoordinatorAssignment.user_id.in_(user_ids))
        .all()
    ) if user_ids else {}

    return [
        StaffMemberResponse(
            **UserResponse.model_validate(u).model_dump(),
            program_name=program_names.get(u.id),
            course_name=course_names.get(u.id),
        )
        for u in users
    ]


def _ensure_ids_exist(db: Session, model, ids, label: str) -> None:
    """400 if any of `ids` is not a row of `model` (e.g. 'Program id(s) not found: [3]')."""
    found = db.query(model.id).filter(model.id.in_(ids)).all()
    found_ids = {row[0] for row in found}
    missing = set(ids) - found_ids
    if missing:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"{label} id(s) not found: {sorted(missing)}")


@router.patch("/admin/staff/{user_id}/role", response_model=UserResponse)
def change_staff_role(
    user_id: int,
    role_in: StaffRoleUpdate,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Promote/demote an existing teacher/program-coordinator/course-coordinator account
    between those three roles. No password is generated or changed - the account keeps
    its existing credentials. Students and admin accounts cannot be retargeted this way.

    Role and scope are changed atomically in one transaction (set role, drop all
    existing assignment rows for this user, insert the new ones) so there's never a
    window where a coordinator has the role but zero scope, or stale scope left over
    from a previous role."""
    user = get_user_or_404(db, user_id)
    if user.role not in PROMOTABLE_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only teacher / program coordinator / course coordinator accounts can be retargeted this way."
        )

    # Validate referenced ids exist before mutating anything.
    if role_in.program_ids:
        _ensure_ids_exist(db, Program, role_in.program_ids, "Program")
    if role_in.course_ids:
        _ensure_ids_exist(db, Course, role_in.course_ids, "Course")

    # A Program Coordinator may only coordinate a single program, and a Course
    # Coordinator's courses must all belong to that same single program - so nobody
    # ends up spread across multiple programs.
    if role_in.role == "program_coordinator" and role_in.program_ids and len(set(role_in.program_ids)) > 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A Program Coordinator may only be assigned to a single program."
        )
    if role_in.role == "course_coordinator" and role_in.course_ids and len(set(role_in.course_ids)) > 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A Course Coordinator may only be assigned to a single course."
        )
    if role_in.role == "course_coordinator" and role_in.course_ids:
        course_program_ids = {
            row[0] for row in db.query(CourseCatalog.program_id)
            .join(Course, Course.catalog_id == CourseCatalog.id)
            .filter(Course.id.in_(role_in.course_ids)).all()
        }
        if len(course_program_ids) > 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A Course Coordinator may only be assigned to courses within a single program."
            )

    user.role = role_in.role

    # Replace this user's entire scope - any prior assignments (from a previous role
    # or an earlier scope edit) are dropped regardless of the new role.
    db.query(ProgramCoordinatorAssignment).filter(ProgramCoordinatorAssignment.user_id == user.id).delete()
    db.query(CourseCoordinatorAssignment).filter(CourseCoordinatorAssignment.user_id == user.id).delete()

    if role_in.role == "program_coordinator" and role_in.program_ids:
        for program_id in role_in.program_ids:
            db.add(ProgramCoordinatorAssignment(user_id=user.id, program_id=program_id))
    if role_in.role == "course_coordinator" and role_in.course_ids:
        for course_id in role_in.course_ids:
            db.add(CourseCoordinatorAssignment(user_id=user.id, course_id=course_id))

    db.commit()
    db.refresh(user)
    return user


@router.get("/admin/staff/{user_id}/scope")
def get_staff_scope(
    user_id: int,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Returns the current Program/Course assignment ids for a staff user, so the admin
    UI can pre-populate the scope picker when re-editing an existing coordinator."""
    user = get_user_or_404(db, user_id)

    program_ids = [row[0] for row in db.query(ProgramCoordinatorAssignment.program_id).filter(
        ProgramCoordinatorAssignment.user_id == user.id
    ).all()]
    course_ids = [row[0] for row in db.query(CourseCoordinatorAssignment.course_id).filter(
        CourseCoordinatorAssignment.user_id == user.id
    ).all()]
    return {"program_ids": program_ids, "course_ids": course_ids}


# UI→API: AdminDashboard.tsx · handleCourseDropdownChange() → adminService.updateStaffAuthorities
# UI→API: AdminDashboard.tsx · handleProgramDropdownChange() → adminService.updateStaffAuthorities
@router.patch("/admin/staff/{user_id}/authorities", response_model=UserResponse)
def update_staff_authorities(
    user_id: int,
    authorities_in: StaffAuthoritiesUpdate,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Grant/revoke Program Coordinator and/or Course Coordinator authority FLAGS on an
    existing teacher account (see User.is_program_coordinator/is_course_coordinator).
    These stack on top of the teacher role and the role/scope-based coordinator system
    above (change_staff_role) - they never replace the base role, so the account keeps
    every teacher capability (uploading content, running their own courses) in addition
    to whatever coordinator authority they're given. Only teacher accounts can hold
    these authorities. Kept alongside the role-based /role endpoint above rather than
    replacing it, since knowledge-graph approval gating (see auth/routes.py
    get_current_course_coordinator) and the catalog/course "manager" check (see
    get_current_course_manager) both key off these flags too."""
    user = get_user_or_404(db, user_id)
    if user.role != "teacher":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only teacher accounts can be given coordinator authority."
        )
    if authorities_in.is_program_coordinator is not None:
        user.is_program_coordinator = authorities_in.is_program_coordinator
    if authorities_in.is_course_coordinator is not None:
        user.is_course_coordinator = authorities_in.is_course_coordinator
    db.commit()
    db.refresh(user)
    return user


# UI→API: AdminDashboard.tsx · fetchRequests() → adminService.listTeacherRequests
@router.get("/admin/teacher-requests", response_model=List[TeacherRequestResponse])
def list_teacher_requests(
    status_filter: Optional[str] = None,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Admin: list teacher-account requests, optionally filtered by status, newest first."""
    query = db.query(TeacherRequest)
    if status_filter:
        query = query.filter(TeacherRequest.status == status_filter.lower())
    all_requests = query.order_by(TeacherRequest.created_at.desc()).all()

    # If the same person requested more than once, only surface their most recent
    # request (the list above is already newest-first, so the first occurrence wins).
    latest_by_email = {}
    for req in all_requests:
        if req.email not in latest_by_email:
            latest_by_email[req.email] = req
    return list(latest_by_email.values())


def _get_pending_request_or_404(db: Session, request_id: int) -> TeacherRequest:
    """Load a teacher request that must still be 'pending' (404 if missing, 400 if already handled)."""
    req = db.query(TeacherRequest).filter(TeacherRequest.id == request_id).first()
    if not req:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Teacher request not found")
    if req.status != "pending":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Request has already been processed")
    return req


# UI→API: AdminDashboard.tsx · "Approve" button (handleApprove) → adminService.approveTeacherRequest
@router.post("/admin/teacher-requests/{request_id}/approve", response_model=TeacherCredentialsResponse)
def approve_teacher_request(
    request_id: int,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Admin: approve a pending teacher request by creating the teacher account and emailing credentials."""
    req = _get_pending_request_or_404(db, request_id)

    credentials = _create_staff_account(db, req.email, req.full_name, "teacher")
    try:
        create_notification(
            db, credentials.id, NotificationType.ACCOUNT_APPROVED,
            title="Teacher account approved",
            message="Your teacher access request was approved. Check your email for login credentials.",
        )
    except Exception as e:
        print(f"Warning: failed to notify approved teacher: {str(e)}")
    req.status = "approved"
    db.commit()
    return credentials


# UI→API: AdminDashboard.tsx · "Reject" button (handleReject) → adminService.rejectTeacherRequest
@router.post("/admin/teacher-requests/{request_id}/reject", response_model=TeacherRequestResponse)
def reject_teacher_request(
    request_id: int,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Admin: mark a pending teacher request as rejected."""
    req = _get_pending_request_or_404(db, request_id)

    req.status = "rejected"
    db.commit()
    db.refresh(req)
    return req
