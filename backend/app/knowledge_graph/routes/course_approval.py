"""Legacy/manual course-level graph approval (mounted under /graph):
  POST /graph/course/{course_id}/approve - coordinator marks the course graph Approved (visible to students)
  POST /graph/course/{course_id}/reject  - coordinator marks the course graph Rejected (hidden from students)
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.knowledge_graph.schemas import CourseGraphStatusResponse
from app.auth.routes import get_current_course_coordinator, CourseScope
from app.notifications.service import create_notification
from app.notifications.types import NotificationType
from app.knowledge_graph.routes._common import _get_coordinator_course

router = APIRouter()


@router.post("/course/{course_id}/approve", response_model=CourseGraphStatusResponse)
def approve_course_graph(
    course_id: int,
    db: Session = Depends(get_db),
    scope: CourseScope = Depends(get_current_course_coordinator)
):
    """Course Coordinator (or admin) approves a course's concept graph, making it
    visible to enrolled students. This is the legacy/manual approval switch, kept
    for the direct-build path - the reviewed pipeline instead uses the per-revision
    approve/reject endpoints below, which also flip this same flag once merged."""
    course = _get_coordinator_course(db, course_id, scope)
    course.graph_status = "Approved"
    db.commit()
    db.refresh(course)
    try:
        create_notification(
            db, course.teacher_id, NotificationType.GRAPH_APPROVED,
            title="Concept graph approved",
            message=f"The concept graph for {course.name} was approved and is now visible to students.",
            link=f"/course/{course.id}/graph",
        )
    except Exception as e:
        print(f"Warning: failed to create graph-approved notification: {str(e)}")
    return course


@router.post("/course/{course_id}/reject", response_model=CourseGraphStatusResponse)
def reject_course_graph(
    course_id: int,
    db: Session = Depends(get_db),
    scope: CourseScope = Depends(get_current_course_coordinator)
):
    """Course Coordinator (or admin) rejects a course's concept graph - it remains
    hidden from students until re-approved."""
    course = _get_coordinator_course(db, course_id, scope)
    course.graph_status = "Rejected"
    db.commit()
    db.refresh(course)
    try:
        # create_notification already emails the teacher in a background thread -
        # a second, synchronous send_notification_email call used to run here too,
        # blocking this request on Gmail SMTP for an email already being sent.
        create_notification(
            db, course.teacher_id, NotificationType.GRAPH_REJECTED,
            title="Concept graph rejected",
            message=f"The concept graph for {course.name} was rejected. Please review and rebuild it.",
            link=f"/course/{course.id}/graph",
        )
    except Exception as e:
        print(f"Warning: failed to create graph-rejected notification: {str(e)}")
    return course
