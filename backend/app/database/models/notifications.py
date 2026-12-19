"""In-app notifications, per-user notification preferences and sent-reminder bookkeeping."""
from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, Text, Boolean, UniqueConstraint, func
from sqlalchemy.orm import relationship
from app.database.connection import Base

class Notification(Base):
    """An in-app notification for a single user, generated server-side in response
    to events elsewhere in the system (enrollment, upload processing, graph review,
    etc.) - see app/notifications/service.py for the emitters and
    app/notifications/types.py for the fixed set of `type` values."""
    __tablename__ = "notifications"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    type = Column(String, nullable=False, index=True)
    title = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    # Frontend route to navigate to when the notification is clicked, e.g.
    # "/course/12". Nullable since some notifications (e.g. account approved) have
    # no natural destination beyond the dashboard the user is already on.
    link = Column(String, nullable=True)
    # Drives icon/color on the frontend: "info" | "success" | "warning" | "error"
    priority = Column(String, nullable=False, default="info")
    is_read = Column(Boolean, default=False, nullable=False, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    read_at = Column(DateTime, nullable=True)

    user = relationship("User", back_populates="notifications")

class NotificationPreference(Base):
    """Per-user opt-out toggles for notification creation, one row per user - created
    lazily on first GET /notification-preferences/me (see
    app/notification_preferences/routes.py). Each column gates one or more
    NotificationType values - see NOTIFICATION_TYPE_TO_PREFERENCE_FIELD in
    app/notifications/service.py for the exact mapping, which is where these columns
    are actually enforced (create_notification/notify_many skip creation when the
    relevant column is False). All default True so existing/new users keep receiving
    everything until they explicitly opt out, mirroring Google Classroom's
    default-on behavior. Classroom's per-class "Class notifications" overrides are
    intentionally NOT modeled here (global toggles only) - noted as a future gap."""
    __tablename__ = "notification_preferences"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False, index=True)

    # Classroom's "Classes you're enrolled in - work and other posts from teachers":
    # announcements, materials, meetings, and new processed course content.
    course_posts = Column(Boolean, default=True, nullable=False)
    # Classroom's due-date reminders / new classwork: assignment_posted.
    assignment_updates = Column(Boolean, default=True, nullable=False)
    # Classroom's "Returned work and grades". This app has no grade-returned
    # notification yet (left to the separate Assignment Evaluation module), so for
    # now this gates the closest existing analogue, assignment_submitted
    # (teacher-facing "a student turned something in").
    grading_updates = Column(Boolean, default=True, nullable=False)
    # Classroom's "Invitations to join classes as a student": enrollment_joined
    # (student side) and enrollment_new_student (teacher side).
    enrollment_updates = Column(Boolean, default=True, nullable=False)
    # No direct Classroom equivalent - this app's content pipeline (file
    # parsing/RAG + concept graph review) has its own async status separate from
    # a teacher's regular posts, so it gets its own toggle rather than being folded
    # into course_posts: file_processing_completed/failed, graph_approved/rejected.
    content_processing_updates = Column(Boolean, default=True, nullable=False)
    # Account/staffing lifecycle: teacher_request_submitted (-> admins) and
    # account_approved (-> newly approved staff user).
    system_updates = Column(Boolean, default=True, nullable=False)

    user = relationship("User")

class ReminderSent(Base):
    """De-duplication log for upcoming-event reminders: one row per (user, event,
    window, event time). The unique constraint is what guarantees a reminder is sent
    once even if two server processes run the reminder pass at the same moment; the
    event time is part of the key so a rescheduled event reminds again."""
    __tablename__ = "reminders_sent"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", "ref_id", "window", "event_at", name="uq_reminder_sent"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    kind = Column(String, nullable=False)       # "meeting" | "exam" | "assignment"
    ref_id = Column(Integer, nullable=False)
    window = Column(String, nullable=False)     # "24h" | "1h"
    event_at = Column(DateTime, nullable=False)
    sent_at = Column(DateTime, server_default=func.now())

class CourseAutomationSettings(Base):
    """Per-course teacher-automation preferences (one row per course, created lazily).

    content_types_json is a list drawn from "study_guide", "quiz", "lecture_notes".
    days_ahead = how many days beyond today the daily job also prepares material for.
    """
    __tablename__ = "course_automation_settings"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, unique=True, index=True)
    auto_generate = Column(Boolean, nullable=False, default=True)
    content_types_json = Column(Text, nullable=False, default='["study_guide", "lecture_notes"]')
    days_ahead = Column(Integer, nullable=False, default=0)
    # How many lectures the course has each week; the day-by-day view splits a week's topics into this many days.
    lectures_per_week = Column(Integer, nullable=False, default=2, server_default="2")
    # Auto rule: merge each finished day's slides and notes into one item (no AI involved).
    auto_merge = Column(Boolean, nullable=False, default=False, server_default="false")
    last_run_at = Column(DateTime, nullable=True)
    last_run_summary_json = Column(Text, nullable=True)
