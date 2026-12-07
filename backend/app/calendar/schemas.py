# Pydantic model for one entry in the aggregated calendar.
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel


class CalendarEvent(BaseModel):
    """One entry in a user's aggregated calendar - either an Assignment due date or
    a Meeting's scheduled time, across every course the user has a stake in (a
    student's active enrollments, or a teacher's own taught courses). Flattened,
    Google-Classroom-Calendar-style, the same way StreamItem flattens the class
    stream - fields that don't apply to a given `type` are simply left None."""
    id: int
    type: str  # "assignment" | "meeting" | "exam" | "live_quiz" | "schedule_topic"
    title: str
    course_id: int
    course_name: str
    date: datetime
    points: Optional[int] = None
    meeting_link: Optional[str] = None
    # Exams: `date` is when it opens and `end_date` when it closes. Meetings: end of the session.
    end_date: Optional[datetime] = None
    # Exam / live-quiz status ("Published", "waiting", ...).
    status: Optional[str] = None
    # False for things only the teacher can see yet (a Draft exam) - the UI shows a
    # "Hidden from students" badge. Students never receive hidden events.
    visible_to_students: bool = True
    # Schedule topics: the topic names planned for that week.
    topics: Optional[List[str]] = None
    # Frontend route to open this event.
    link: Optional[str] = None

    class Config:
        from_attributes = True
