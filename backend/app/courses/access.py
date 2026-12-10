"""Shared "is this user actually in this course" check - Google-Classroom-style
scoping: viewing a course's content/concept graph is not just gated by role, it's
gated by actually being the teacher who owns it, a student enrolled in it, or an
oversight role (admin/coordinator). Without this, any two logged-in users could
view/search/download each other's course material just by guessing course IDs.
"""
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from app.database.models import (
    Course, CourseCatalog, CourseCoordinatorAssignment, Enrollment,
    ProgramCoordinatorAssignment, User,
)

OVERSIGHT_ROLES = ("admin", "program_coordinator", "course_coordinator")
ACTIVE_ENROLLMENT_STATUSES = ("Active", "Completed")


def coordinator_covers_course(db: Session, course: Course, user: User) -> bool:
    """True when a coordinator is actually assigned to this course: a Course
    Coordinator via its catalog subject (or a legacy section-level row), or a
    Program Coordinator via the program its catalog subject belongs to. Being a
    coordinator is not a blanket pass - only the courses assigned to them."""
    if course.catalog_id is not None and db.query(CourseCoordinatorAssignment.id).filter(
        CourseCoordinatorAssignment.user_id == user.id,
        CourseCoordinatorAssignment.catalog_id == course.catalog_id,
    ).first():
        return True
    if db.query(CourseCoordinatorAssignment.id).filter(
        CourseCoordinatorAssignment.user_id == user.id,
        CourseCoordinatorAssignment.course_id == course.id,
    ).first():
        return True
    if course.catalog_id is not None:
        program_id = db.query(CourseCatalog.program_id).filter(
            CourseCatalog.id == course.catalog_id
        ).scalar()
        if program_id is not None and db.query(ProgramCoordinatorAssignment.id).filter(
            ProgramCoordinatorAssignment.user_id == user.id,
            ProgramCoordinatorAssignment.program_id == program_id,
        ).first():
            return True
    return False


def assert_course_access(db: Session, course: Course, user: User) -> None:
    """Raises 403 unless the user may view this course's content: its teacher, an
    actively-enrolled student, or an oversight role/authority - admin, a dedicated
    program_coordinator/course_coordinator role account, or a teacher holding
    program/course coordinator authority via the additive is_program_coordinator/
    is_course_coordinator flags (see database/models.py; both mechanisms exist in
    this codebase, see auth/routes.py _is_program_coordinator/_is_course_coordinator)."""
    if user.role.lower() == "admin":
        return
    if course.teacher_id == user.id:
        return
    if (
        user.role.lower() in OVERSIGHT_ROLES
        or user.is_program_coordinator
        or user.is_course_coordinator
    ) and coordinator_covers_course(db, course, user):
        return
    if user.role.lower() == "student":
        enrolled = (
            db.query(Enrollment)
            .filter(
                Enrollment.course_id == course.id,
                Enrollment.student_id == user.id,
                Enrollment.status.in_(ACTIVE_ENROLLMENT_STATUSES),
            )
            .first()
        )
        if enrolled:
            return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You don't have access to this course's content."
    )


# ───────────────────────── shared lookups / guards ─────────────────────────
# One copy of the course lookups every route module used to re-declare privately.
# Behaviour (status codes + messages) is identical to the old per-module copies - the
# frontend depends on those messages, so do not reword them.

def get_course_or_404(db: Session, course_id: int) -> Course:
    """Fetch the course by id or raise 404 "Course not found"."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    return course


def get_owned_course_or_403(db: Session, course_id: int, teacher: User) -> Course:
    """404 if the course doesn't exist, 403 if this teacher isn't its instructor
    (exams and the question bank use this stricter two-step answer)."""
    course = get_course_or_404(db, course_id)
    if course.teacher_id != teacher.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="You are not the instructor of this course."
        )
    return course


def get_owned_course_or_404(db: Session, course_id: int, teacher: User) -> Course:
    """Single 404 for "missing OR not yours" - doesn't reveal that someone else's course
    exists (concept graph and schedule routes use this)."""
    course = db.query(Course).filter(Course.id == course_id, Course.teacher_id == teacher.id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found or you are not the instructor.",
        )
    return course


def require_student(user: User, detail: str) -> None:
    """Raise 403 with the caller-specific `detail` unless the user is a student."""
    if user.role.lower() != "student":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
