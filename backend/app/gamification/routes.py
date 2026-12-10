# Gamification API: course leaderboard, a student's own points/badges summary, and the
# global badge catalog. Awarding itself happens in service.py, not via these endpoints.
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404
from app.database.connection import get_db
from app.database.models import Badge, Course, StudentPoints, User
from app.gamification.schemas import BadgeOut, LeaderboardEntry, MyGamificationSummary
from app.gamification import service as gamification_service
from app.auth.routes import get_current_user, get_current_student
from app.courses.access import assert_course_access
from app.core import simple_cache

# Two routers: course-scoped endpoints under /courses, and the badge catalog under /gamification.
router = APIRouter(prefix="/courses", tags=["Gamification"])
catalog_router = APIRouter(prefix="/gamification", tags=["Gamification"])


# UI→API: Gamification.tsx · (module level)() → gamificationService.getLeaderboard
@router.get("/{course_id}/gamification/leaderboard", response_model=list[LeaderboardEntry])
def get_leaderboard(
    course_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Top students by points in this course - visible to everyone with course
    access (students see their classmates' rank, same as a real classroom
    leaderboard would work)."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)

    # Builds the leaderboard rows; wrapped so the result can be cached briefly.
    def _compute():
        rows = gamification_service.get_leaderboard(db, course_id, limit=20)
        return [
            LeaderboardEntry(
                student_id=r.student_id,
                student_name=r.student.full_name if r.student else "Unknown",
                total_points=r.total_points,
                current_streak_days=r.current_streak_days,
                rank=i + 1,
            )
            for i, r in enumerate(rows)
        ]

    # Short TTL - every student viewing a course sees the same leaderboard, so
    # this absorbs repeat loads without meaningfully stale rankings (same
    # tradeoff a real game leaderboard makes).
    return simple_cache.get_or_compute(f"gamification:leaderboard:{course_id}", ttl_seconds=10, compute=_compute)


# UI→API: Gamification.tsx · (module level)() → gamificationService.getMySummary
@router.get("/{course_id}/gamification/my-summary", response_model=MyGamificationSummary)
def get_my_summary(
    course_id: int,
    db: Session = Depends(get_db),
    current_student: User = Depends(get_current_student),
):
    """The current student's own points/streak/badges for this course - what
    drives their gamification widget on the course page."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_student)

    points_row = (
        db.query(StudentPoints)
        .filter(StudentPoints.student_id == current_student.id, StudentPoints.course_id == course_id)
        .first()
    )
    badges = gamification_service.get_student_badges(db, current_student.id, course_id)

    return MyGamificationSummary(
        course_id=course_id,
        total_points=points_row.total_points if points_row else 0,
        current_streak_days=points_row.current_streak_days if points_row else 0,
        longest_streak_days=points_row.longest_streak_days if points_row else 0,
        badges=[BadgeOut.model_validate(sb.badge) for sb in badges],
    )


# UI→API: Gamification.tsx · (module level)() → gamificationService.listAllBadges
@catalog_router.get("/badges", response_model=list[BadgeOut])
def list_all_badges(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """The full badge catalog (earned or not) - lets students see what's still
    achievable, Duolingo-style."""
    return db.query(Badge).all()
