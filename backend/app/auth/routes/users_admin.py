"""Admin user management: account status, listing/search, edit, delete, CSV export and
the platform activity log.

Endpoints (mounted under /api/auth, all admin-only):
- PATCH  /admin/users/{user_id}/status - suspend or reactivate an account.
- GET    /admin/all-users              - list users (filter by role, search, active status).
- PUT    /admin/users/{user_id}        - edit a user's name, email, role or active flag.
- DELETE /admin/users/{user_id}        - permanently delete a user and their dependent rows.
- GET    /admin/users/export-csv       - export matching users as CSV.
- GET    /admin/logs                   - unified recent-activity feed (registrations, enrollments, ...).
"""
import csv
import io
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func as sqlfunc, or_
from sqlalchemy.orm import Session

from app.auth.routes.common import get_user_or_404
from app.auth.routes.dependencies import get_current_admin
from app.auth.schemas import UserAdminUpdate, UserResponse, UserStatusUpdate
from app.courses.services import delete_course_cascade
from app.database.connection import get_db
from app.database.models import (
    AssignmentSubmission, ChatMessage, Comment, Course, CourseCoordinatorAssignment,
    EmailVerificationToken, Enrollment, NotificationPreference, PasswordResetToken,
    ProgramCoordinatorAssignment, TeacherRequest, User,
)

router = APIRouter()


def _filter_search_and_active(query, search: Optional[str], is_active: Optional[bool]):
    """Apply the shared 'name/email contains' and 'active status' filters of the user list/export."""
    if search:
        q = f"%{search.lower()}%"
        query = query.filter(
            or_(sqlfunc.lower(User.full_name).like(q), sqlfunc.lower(User.email).like(q))
        )
    if is_active is not None:
        query = query.filter(User.is_active == is_active)
    return query


# --- Admin: account status (suspend/reactivate) ---

@router.patch("/admin/users/{user_id}/status", response_model=UserResponse)
def update_user_status(
    user_id: int,
    status_in: UserStatusUpdate,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Suspend or reactivate a user account. A suspended (is_active=False) account
    cannot log in or perform authenticated actions (see get_current_user/login above)."""
    user = get_user_or_404(db, user_id)

    user.is_active = status_in.is_active
    db.commit()
    db.refresh(user)
    return user


# --- Admin: User & Student Management & CSV Export ---

# UI→API: AdminDashboard.tsx · fetchUsers() → adminService.listAllUsers
@router.get("/admin/all-users", response_model=List[UserResponse])
def list_all_users(
    role: Optional[str] = None,
    search: Optional[str] = None,
    is_active: Optional[bool] = None,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Retrieve all users. Filter by role, search (name/email substring), and active
    status. "program_coordinator"/"course_coordinator" match both the legacy
    exclusive role AND additive-flag teachers (is_program_coordinator/
    is_course_coordinator) - without this, filtering by either only ever found
    old-model accounts and showed "no users" for every teacher promoted via the
    newer flag-based Manage Staff Roles panel."""
    query = db.query(User)
    if role == "program_coordinator":
        query = query.filter(or_(User.role == "program_coordinator", User.is_program_coordinator.is_(True)))
    elif role == "course_coordinator":
        query = query.filter(or_(User.role == "course_coordinator", User.is_course_coordinator.is_(True)))
    elif role:
        query = query.filter(User.role == role.lower())
    query = _filter_search_and_active(query, search, is_active)
    return query.order_by(User.id.desc()).all()


# UI→API: AdminDashboard.tsx · "Full Name" button (handleSaveUserEdit) → adminService.updateUser
@router.put("/admin/users/{user_id}", response_model=UserResponse)
def update_user_details(
    user_id: int,
    user_in: UserAdminUpdate,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Admin endpoint to edit a user's full name, email, role, or active status."""
    user = get_user_or_404(db, user_id)

    if user_in.full_name is not None:
        user.full_name = user_in.full_name.strip()
    if user_in.email is not None:
        existing = db.query(User).filter(User.email == user_in.email.strip(), User.id != user_id).first()
        if existing:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Email is already used by another user")
        user.email = user_in.email.strip()
    if user_in.role is not None:
        user.role = user_in.role.lower()
    if user_in.is_active is not None:
        user.is_active = user_in.is_active

    db.commit()
    db.refresh(user)
    return user


# UI→API: AdminDashboard.tsx · "UserId" button (handleDeleteUserAccount) → adminService.deleteUser
@router.delete("/admin/users/{user_id}")
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Admin endpoint to permanently delete a student, teacher, or coordinator account.

    Only Course/Enrollment/UploadedFile/Notification cascade automatically via
    their SQLAlchemy relationship on User - every other table with a FK to
    users.id (assignments, announcements, materials, meetings, comments, chat
    history, notification preferences, coordinator scope assignments, password
    reset tokens, email verification tokens) has no cascade configured, so a plain
    `db.delete(user)` raises a foreign-key IntegrityError for any user with real
    activity (which is effectively every non-throwaway account, and - since
    EmailVerificationToken is now created for every self-registered student at
    signup - effectively every student account at all). This explicitly clears
    those dependents first, in dependency order, before deleting the user row."""
    if user_id == current_admin.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot delete your own admin account")

    user = get_user_or_404(db, user_id)

    # Courses this user teaches - reuse the same cascade-safe course deletion
    # used by the admin/coordinator "delete course" endpoints, which also
    # clears graph_build_jobs/graph_revisions/graph_edit_proposals (schema-drift
    # tables with no SQLAlchemy model but still FK'd to courses.id at the DB
    # level - missing this was the earlier cause of "delete" failing for any
    # teacher whose course had ever gone through knowledge-graph review).
    owned_courses = db.query(Course).filter(Course.teacher_id == user_id).all()
    for course in owned_courses:
        delete_course_cascade(db, course)

    # This user's own activity as a student/participant, regardless of course ownership.
    db.query(AssignmentSubmission).filter(AssignmentSubmission.student_id == user_id).delete(synchronize_session=False)
    db.query(Comment).filter(Comment.author_id == user_id).delete(synchronize_session=False)
    db.query(ChatMessage).filter(ChatMessage.user_id == user_id).delete(synchronize_session=False)
    db.query(NotificationPreference).filter(NotificationPreference.user_id == user_id).delete(synchronize_session=False)
    db.query(ProgramCoordinatorAssignment).filter(ProgramCoordinatorAssignment.user_id == user_id).delete(synchronize_session=False)
    db.query(CourseCoordinatorAssignment).filter(CourseCoordinatorAssignment.user_id == user_id).delete(synchronize_session=False)
    db.query(PasswordResetToken).filter(PasswordResetToken.user_id == user_id).delete(synchronize_session=False)
    db.query(EmailVerificationToken).filter(EmailVerificationToken.user_id == user_id).delete(synchronize_session=False)

    db.delete(user)  # cascades Course -> Enrollment/UploadedFile/ContentChunk, and Notification
    db.commit()
    return {"message": f"User {user.email} successfully deleted"}


# UI→API: AdminDashboard.tsx · "Csv" button (handleExportCsv) → adminService.exportUsersCsv
@router.get("/admin/users/export-csv")
def export_users_csv(
    role: Optional[str] = None,
    search: Optional[str] = None,
    is_active: Optional[bool] = None,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Export matching users to CSV — honours same filters as list_all_users."""
    query = db.query(User)
    if role:
        query = query.filter(User.role == role.lower())
    query = _filter_search_and_active(query, search, is_active)
    users = query.order_by(User.id.asc()).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID", "Full Name", "Email", "Role", "Active"])

    for u in users:
        writer.writerow([
            u.id,
            u.full_name,
            u.email,
            u.role,
            "Yes" if u.is_active else "No",
        ])

    output.seek(0)
    fname_role = f"_{role}" if role else ""
    filename = f"conceptintel_users{fname_role}.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


# --- Admin: Activity Log ---

# UI→API: AdminDashboard.tsx · "Refresh" button (fetchLogs) → adminService.listAdminLogs
@router.get("/admin/logs")
def get_admin_logs(
    event_type: Optional[str] = None,
    db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin)
):
    """Aggregate recent platform events into a unified activity feed for the admin.
    event_type values: 'registration' | 'enrollment' | 'request' | 'course'"""
    events = []

    if not event_type or event_type == "registration":
        recent_users = db.query(User).order_by(User.id.desc()).limit(40).all()
        for u in recent_users:
            events.append({
                "event_type": "registration",
                "description": f"{u.full_name} registered as {u.role}",
                "actor": u.full_name,
                "actor_email": u.email,
                "role": u.role,
                "is_active": u.is_active,
                "timestamp": None,
                "sort_key": u.id,
            })

    if not event_type or event_type == "enrollment":
        # One joined query instead of a student and a course lookup per enrollment.
        recent_enrollments = (
            db.query(Enrollment, User, Course)
            .join(User, User.id == Enrollment.student_id)
            .join(Course, Course.id == Enrollment.course_id)
            .order_by(Enrollment.enrolled_at.desc())
            .limit(40)
            .all()
        )
        for e, student, course in recent_enrollments:
            if student and course:
                events.append({
                    "event_type": "enrollment",
                    "description": f"{student.full_name} enrolled in {course.name}",
                    "actor": student.full_name,
                    "actor_email": student.email,
                    "role": "student",
                    "is_active": student.is_active,
                    "timestamp": e.enrolled_at.isoformat() if e.enrolled_at else None,
                    "sort_key": e.enrolled_at.timestamp() if e.enrolled_at else 0,
                    "extra": course.name,
                })

    if not event_type or event_type == "request":
        recent_requests = (
            db.query(TeacherRequest)
            .order_by(TeacherRequest.created_at.desc())
            .limit(40)
            .all()
        )
        for r in recent_requests:
            events.append({
                "event_type": "request",
                "description": f"{r.full_name} submitted teacher access request ({r.status})",
                "actor": r.full_name,
                "actor_email": r.email,
                "role": "applicant",
                "is_active": True,
                "status": r.status,
                "timestamp": r.created_at.isoformat() if r.created_at else None,
                "sort_key": r.created_at.timestamp() if r.created_at else 0,
            })

    if not event_type or event_type == "course":
        recent_courses = db.query(Course).order_by(Course.id.desc()).limit(30).all()
        # One query for all the teachers instead of one per course.
        teachers_by_id = {
            t.id: t for t in db.query(User).filter(User.id.in_({c.teacher_id for c in recent_courses})).all()
        } if recent_courses else {}
        for c in recent_courses:
            teacher = teachers_by_id.get(c.teacher_id)
            events.append({
                "event_type": "course",
                "description": f"Course “{c.name}” created" + (f" by {teacher.full_name}" if teacher else ""),
                "actor": teacher.full_name if teacher else "Unknown",
                "actor_email": teacher.email if teacher else "",
                "role": "teacher",
                "is_active": True,
                "timestamp": None,
                "sort_key": c.id,
                "extra": c.code or "",
            })

    # Sort: events with timestamps first (desc), then sort-key desc for others
    events.sort(key=lambda x: x.get("sort_key") or 0, reverse=True)
    return events[:100]
