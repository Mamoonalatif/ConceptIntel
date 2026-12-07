# Calendar endpoint: assignment due dates, meetings, exams, live quizzes and schedule topics across the user's courses.
import json
from datetime import datetime, timedelta, time as dtime
from typing import List
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import (
    Assignment, Course, CourseSchedule, Enrollment, Exam, LiveQuizSession, Meeting, User,
)
from app.calendar.schemas import CalendarEvent
from app.auth.routes import get_current_user

router = APIRouter(prefix="/calendar", tags=["Calendar"])


def _student_course_ids(db: Session, user: User) -> List[int]:
    """Same "active enrollment" join pattern as students/routes.py get_my_todo."""
    return [
        row[0] for row in (
            db.query(Course.id)
            .join(Enrollment, (Enrollment.course_id == Course.id) & (Enrollment.student_id == user.id) & (Enrollment.status == "Active"))
            .all()
        )
    ]


# IDs of courses the user teaches.
def _teacher_course_ids(db: Session, user: User) -> List[int]:
    return [row[0] for row in db.query(Course.id).filter(Course.teacher_id == user.id).all()]


# Builds date-sorted CalendarEvents for the given courses. Students only get what they can
# actually see (Published exams, live quizzes, the week-by-week schedule topics).
def _events_for_course_ids(db: Session, course_ids: List[int], is_student: bool = False) -> List[CalendarEvent]:
    if not course_ids:
        return []

    events: List[CalendarEvent] = []

    assignment_rows = (
        db.query(Assignment, Course)
        .join(Course, Assignment.course_id == Course.id)
        .filter(Assignment.course_id.in_(course_ids), Assignment.due_date.isnot(None))
        .all()
    )
    for assignment, course in assignment_rows:
        events.append(CalendarEvent(
            id=assignment.id,
            type="assignment",
            title=assignment.title,
            course_id=course.id,
            course_name=course.name,
            date=assignment.due_date,
            points=assignment.points,
            link=f"/course/{course.id}",
        ))

    meeting_rows = (
        db.query(Meeting, Course)
        .join(Course, Meeting.course_id == Course.id)
        .filter(Meeting.course_id.in_(course_ids))
        .all()
    )
    for meeting, course in meeting_rows:
        events.append(CalendarEvent(
            id=meeting.id,
            type="meeting",
            title=meeting.title,
            course_id=course.id,
            course_name=course.name,
            date=meeting.scheduled_at,
            meeting_link=meeting.meeting_link,
            end_date=(meeting.scheduled_at + timedelta(minutes=meeting.duration_minutes))
            if meeting.duration_minutes else None,
            link=f"/course/{course.id}",
        ))

    events.extend(_exam_events(db, course_ids, is_student))
    events.extend(_live_quiz_events(db, course_ids))
    events.extend(_schedule_topic_events(db, course_ids))

    events.sort(key=lambda e: e.date)
    return events


# Exams with an open and/or close time. Drafts are teacher-only (flagged, never sent to students).
def _exam_events(db: Session, course_ids: List[int], is_student: bool) -> List[CalendarEvent]:
    q = (
        db.query(Exam, Course).join(Course, Exam.course_id == Course.id)
        .filter(Exam.course_id.in_(course_ids), (Exam.opens_at.isnot(None)) | (Exam.closes_at.isnot(None)))
    )
    if is_student:
        q = q.filter(Exam.status == "Published")
    out = []
    for exam, course in q.all():
        out.append(CalendarEvent(
            id=exam.id, type="exam", title=exam.title,
            course_id=course.id, course_name=course.name,
            date=exam.opens_at or exam.closes_at,
            end_date=exam.closes_at if exam.opens_at else None,
            status=exam.status, visible_to_students=exam.status == "Published",
            link=f"/course/{course.id}",
        ))
    return out


# Live quizzes that are running (or ended in the last two weeks), dated by when they started.
def _live_quiz_events(db: Session, course_ids: List[int]) -> List[CalendarEvent]:
    cutoff = datetime.utcnow() - timedelta(days=14)
    rows = (
        db.query(LiveQuizSession, Course).join(Course, LiveQuizSession.course_id == Course.id)
        .filter(LiveQuizSession.course_id.in_(course_ids),
                (LiveQuizSession.status != "ended") | (LiveQuizSession.created_at >= cutoff))
        .all()
    )
    return [
        CalendarEvent(
            id=quiz.id, type="live_quiz", title=quiz.title,
            course_id=course.id, course_name=course.name,
            date=quiz.started_at or quiz.created_at or datetime.utcnow(),
            end_date=quiz.ended_at, status=quiz.status, link=f"/course/{course.id}",
        )
        for quiz, course in rows
    ]


# One event per schedule week: Course.start_date + 7 days * the session's position.
# Courses without a start date have no way to place the weeks, so they are skipped.
def _schedule_topic_events(db: Session, course_ids: List[int]) -> List[CalendarEvent]:
    rows = (
        db.query(CourseSchedule, Course).join(Course, CourseSchedule.course_id == Course.id)
        .filter(CourseSchedule.course_id.in_(course_ids), Course.start_date.isnot(None)).all()
    )
    out = []
    for schedule, course in rows:
        for sess in schedule.sessions:
            try:
                topics = [str(t) for t in json.loads(sess.topics_json or "[]")]
            except (ValueError, TypeError):
                topics = []
            if not topics and not sess.title:
                continue
            out.append(CalendarEvent(
                id=sess.id, type="schedule_topic",
                title=sess.title or ", ".join(topics[:2]) or sess.week_label,
                course_id=course.id, course_name=course.name,
                date=datetime.combine(course.start_date, dtime(9, 0)) + timedelta(days=7 * (sess.order_index or 0)),
                topics=topics, link=f"/course/{course.id}",
            ))
    return out


# GET /calendar/me - events for the student's enrollments or the staff user's taught courses.
@router.get("/me", response_model=List[CalendarEvent])
def get_my_calendar(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Aggregated calendar - assignment due dates, meetings, exams (open/close), live quizzes and schedule topics - across every
    course the current user has a stake in, the Google-Classroom-Calendar-style
    view. A student sees their active enrollments; a teacher sees the courses they
    teach. Admin/program/course coordinator aren't this feature's primary audience
    (per platform design, oversight roles aren't tied to a fixed set of courses the
    same way), so they get their own taught courses if any (usually none), otherwise
    an empty list rather than every course platform-wide."""
    role = current_user.role.lower()

    if role == "student":
        course_ids = _student_course_ids(db, current_user)
    elif role in ("teacher", "admin", "program_coordinator", "course_coordinator"):
        # Reuses the same "courses I teach" lookup for every staff-ish role - only
        # ever non-empty for an actual teacher (or a staff account that also
        # happens to teach a course), which is the desired behavior here.
        course_ids = _teacher_course_ids(db, current_user)
    else:
        course_ids = []

    return _events_for_course_ids(db, course_ids, is_student=(role == "student"))
