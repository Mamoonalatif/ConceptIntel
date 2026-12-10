"""Background notification helpers for the assignments API (no endpoints).

- _notify_assignment_posted_background - off-request-thread fan-out of the
  "New assignment" notification to a course's students (used by POST
  /courses/{course_id}/assignments).
"""
from app.database.connection import SessionLocal
from app.database.models import Assignment, Course
from app.notifications.service import notify_course_students
from app.notifications.types import NotificationType
from app.notifications.ai_summary import generate_posting_summary


def _notify_assignment_posted_background(course_id: int, assignment_id: int) -> None:
    """Runs off the request thread - see the call site in create_assignment for
    why (an inline LLM call there made every "Post Assignment" click wait on it).

    Split into two short-lived DB sessions around the LLM call rather than one
    long-lived one held open across it: generate_posting_summary can take up to
    60 seconds (3 retries), and a pooled connection checked out for that whole
    window - multiplied by however many teachers post something around the same
    time - is exactly the kind of thing that starves the pool for every OTHER
    request the app is serving, unrelated ones included. Fetching first, closing,
    then reopening only to write keeps each checkout down to milliseconds."""
    bg_db = SessionLocal()
    try:
        course = bg_db.query(Course).filter(Course.id == course_id).first()
        assignment = bg_db.query(Assignment).filter(Assignment.id == assignment_id).first()
        if not course or not assignment:
            return
        due_str = f" Due {assignment.due_date.strftime('%b %d, %Y %I:%M %p')}." if assignment.due_date else ""
        points_str = f" Worth {assignment.points} points." if assignment.points else ""
        content = f"Posted in {course.name}.{due_str}{points_str} {assignment.description or ''}".strip()
        title = assignment.title
    finally:
        bg_db.close()

    try:
        summary = generate_posting_summary("assignment", title, content)
        bg_db = SessionLocal()
        try:
            notify_course_students(
                bg_db, course_id, NotificationType.ASSIGNMENT_POSTED,
                title=f"New assignment: {title}",
                message=summary,
                link=f"/course/{course_id}",
            )
        finally:
            bg_db.close()
    except Exception as e:
        print(f"Warning: failed to create assignment notifications: {str(e)}")
