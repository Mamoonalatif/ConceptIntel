"""Academic structure and enrolment: programs, the course catalog, courses, enrollments, schedules and coordinator assignments."""
from sqlalchemy import Column, Integer, String, Float, ForeignKey, DateTime, Date, Text, Boolean, UniqueConstraint, func
from sqlalchemy.orm import relationship, backref
from app.database.connection import Base

class Program(Base):
    """A degree program (e.g. "Computer Science") that groups CourseCatalog entries.
    A Program Coordinator is scoped to one or more Programs (see
    ProgramCoordinatorAssignment) - courses don't carry a program directly, it's
    always derived through course.catalog_entry.program_id."""
    __tablename__ = "programs"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, nullable=False)
    code = Column(String, nullable=True)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    catalog_entries = relationship("CourseCatalog", back_populates="program")

class CourseCatalog(Base):
    """Predefined catalog of course offerings. Only admins/program coordinators may
    add/edit/remove entries; teachers may only pick from this list when creating a
    Course instance."""
    __tablename__ = "course_catalog"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    code = Column(String, nullable=False)

    # Self-referencing prerequisite mapping (lives on the catalog, not the course instance)
    prerequisite_catalog_id = Column(Integer, ForeignKey("course_catalog.id"), index=True, nullable=True)
    prerequisite = relationship("CourseCatalog", remote_side=[id], backref="dependent_catalog_entries")

    # Nullable because this column was added after CourseCatalog already existed in
    # production (see backend/scripts/add_program_column.py for the one-time backfill) -
    # new rows should always set it going forward.
    program_id = Column(Integer, ForeignKey("programs.id"), index=True, nullable=True)
    program = relationship("Program", back_populates="catalog_entries")

class Course(Base):
    """A course instance taught by one teacher in a semester; students join via enrollment_code."""
    __tablename__ = "courses"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    code = Column(String, nullable=True)  # Course code like "CS-201" (populated from catalog entry)
    semester = Column(String, nullable=False)
    enrollment_code = Column(String, unique=True, index=True, nullable=False)
    max_students = Column(Integer, nullable=True)
    status = Column(String, default="Draft")  # "Draft", "Open", "Closed"

    # Teacher-chosen class theme color (Google Classroom-style banner customization) -
    # a CSS color/gradient key from the frontend's fixed palette (see
    # frontend/src/lib/courseTheme.ts). Null means "use the auto-derived default",
    # same as before this field existed.
    theme_color = Column(String, nullable=True)

    description = Column(Text, nullable=True)
    enrollment_start = Column(Date, nullable=True)
    enrollment_end = Column(Date, nullable=True)
    start_date = Column(Date, nullable=True)
    end_date = Column(Date, nullable=True)

    # Catalog entry this course instance was created from
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), index=True, nullable=True)
    catalog_entry = relationship("CourseCatalog")

    # Concept graph review state, set by a Course Coordinator - students may only
    # view a course's concept graph once it is "Approved" (see knowledge_graph/routes.py).
    graph_status = Column(String, default="Pending", nullable=False)  # "Pending", "Approved", "Rejected"

    # Self-referencing prerequisite course relationship. Derived server-side from the
    # catalog entry's prerequisite_catalog_id at creation time (see courses/routes.py) -
    # not directly editable by teachers.
    prerequisite_course_id = Column(Integer, ForeignKey("courses.id"), index=True, nullable=True)

    teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)

    # Relationships
    teacher = relationship("User", back_populates="courses_taught")
    enrollments = relationship("Enrollment", back_populates="course", cascade="all, delete-orphan")
    uploaded_files = relationship("UploadedFile", back_populates="course", cascade="all, delete-orphan")

    # Self-referencing relationships
    prerequisite = relationship("Course", remote_side=[id], backref="dependent_courses")

class Enrollment(Base):
    """Links a student to a course; the unique constraint prevents duplicate enrollments."""
    __tablename__ = "enrollments"
    __table_args__ = (
        UniqueConstraint("student_id", "course_id", name="uq_student_course_enrollment"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    course_id = Column(Integer, ForeignKey("courses.id"), index=True, nullable=False)
    status = Column(String, default="Active")  # "Active", "Completed", "Dropped"
    enrolled_at = Column(DateTime, server_default=func.now())
    progress = Column(Float, default=0.0)  # Completion progress percentage (0.0 to 100.0)
    last_accessed = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    student = relationship("User", back_populates="enrollments")
    course = relationship("Course", back_populates="enrollments")

class CourseSchedule(Base):
    """The teacher-editable week/session -> topics outline for a course, shown to
    students and teachers as a lightweight preview of what's coming, ahead of the
    full (Neo4j) concept graph. One row per Course (a teacher's own section plan,
    not a shared-catalog artifact like the concept graph).

    No coordinator-approval gate: a generate/edit action writes straight to
    `sessions`, which is simply what students and teachers currently see - a
    schedule is one teacher's own section plan, not shared curriculum data like
    the concept graph, so there's no "one teacher's edit becomes visible to every
    other section" risk to guard against.

    `pending_sessions_json`/`decided_by_id`/`decision_notes` are unused leftovers
    from an earlier version of this feature that DID gate schedule changes behind
    approval - left in place (nullable, always NULL going forward) rather than
    migrated out, since dropping a column needs a manual ALTER in this no-Alembic
    project and there's no live data to lose."""
    __tablename__ = "course_schedules"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, unique=True, index=True)
    source_file_id = Column(Integer, ForeignKey("uploaded_files.id"), index=True, nullable=True)
    status = Column(String, nullable=False, default="Draft")
    # "Draft" | "Approved" | "Failed" - "Approved" just means "has sessions", not
    # "was approved by someone"; kept from the earlier approval-gated version.
    generated_by_ai = Column(Boolean, nullable=False, default=False)
    pending_sessions_json = Column(Text, nullable=True)  # unused, see class docstring
    # Who most recently generated/edited this schedule.
    submitted_by_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    decided_by_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)  # unused, see class docstring
    decision_notes = Column(Text, nullable=True)  # unused, see class docstring
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    course = relationship("Course")
    sessions = relationship(
        "ScheduleSession", back_populates="schedule",
        cascade="all, delete-orphan", order_by="ScheduleSession.order_index",
    )

class ScheduleSession(Base):
    """One approved week/session row of a CourseSchedule: a shallow list of topic
    names (not full Concept nodes - no description/difficulty/prerequisites), plus
    optional links to the concepts they later expand into once the full graph exists."""
    __tablename__ = "schedule_sessions"

    id = Column(Integer, primary_key=True, index=True)
    schedule_id = Column(Integer, ForeignKey("course_schedules.id"), nullable=False, index=True)
    order_index = Column(Integer, nullable=False, default=0)
    week_label = Column(String, nullable=False)
    title = Column(String, nullable=True)
    topics_json = Column(Text, nullable=False, default="[]")
    linked_concept_ids_json = Column(Text, nullable=True)

    schedule = relationship("CourseSchedule", back_populates="sessions")

class ProgramCoordinatorAssignment(Base):
    """M2M: which Program(s) a given Program Coordinator user is scoped to. Absence of
    any row for a user does NOT mean unrestricted access - only "admin" role bypasses
    scoping entirely (see auth/routes.py resolve_program_ids)."""
    __tablename__ = "program_coordinator_assignments"
    __table_args__ = (
        UniqueConstraint("user_id", "program_id", name="uq_program_coordinator_assignment"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    program_id = Column(Integer, ForeignKey("programs.id"), nullable=False, index=True)
    created_at = Column(DateTime, server_default=func.now())

    user = relationship("User", backref="program_coordinator_assignments")
    program = relationship("Program", backref="coordinator_assignments")

class CourseCoordinatorAssignment(Base):
    """Which catalog SUBJECT a Course Coordinator is scoped to - not a specific
    running section. This matters because the concept graph itself is shared
    per catalog subject (see knowledge_graph/services.py Neo4jService), so a
    coordinator's approval authority over graph revisions naturally applies to
    the subject, not to whichever section happens to exist. It also lets a
    coordinator be assigned to a subject (e.g. "Applied Physics") before any
    teacher has created a running section for it yet.

    course_id is kept, nullable, only for the older exclusive-role assignment
    path (auth/routes.py change_staff_role) which predates this catalog-based
    model and still writes section-level rows - resolve_catalog_ids() in
    auth/routes.py reads both and unions them into one scope. New assignments
    (courses/routes.py assign_course_coordinator) only ever set catalog_id."""
    __tablename__ = "course_coordinator_assignments"
    __table_args__ = (
        UniqueConstraint("user_id", "course_id", name="uq_course_coordinator_assignment"),
        UniqueConstraint("user_id", "catalog_id", name="uq_course_coordinator_catalog_assignment"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=True, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), nullable=True, index=True)
    created_at = Column(DateTime, server_default=func.now())

    user = relationship("User", backref="course_coordinator_assignments")
    course = relationship("Course", backref="coordinator_assignments")
    catalog_entry = relationship("CourseCatalog")

class Meeting(Base):
    """A teacher-posted live-session/lecture link (e.g. Zoom/Meet) with a scheduled
    time - purely informational, the app itself does not host the call."""
    __tablename__ = "meetings"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    meeting_link = Column(String, nullable=False)
    scheduled_at = Column(DateTime, nullable=False)
    duration_minutes = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    updated_at = Column(DateTime, nullable=True)

    course = relationship("Course")
    teacher = relationship("User")

class Announcement(Base):
    """A teacher's post to a course's class stream (Google Classroom-style). Visible
    to the teacher and any user with course access (see courses/access.py) - students
    only once actively enrolled."""
    __tablename__ = "announcements"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    updated_at = Column(DateTime, nullable=True)

    course = relationship("Course")
    teacher = relationship("User")

class Comment(Base):
    """A private note thread on a piece of course content (assignment,
    announcement, or material). Only the author and the course's teacher(s)
    can see a given thread - other students never see each other's comments,
    keeping this a 1:1 student<->teacher channel rather than a public reply
    feed."""
    __tablename__ = "comments"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    target_type = Column(String, nullable=False, index=True)  # "assignment" | "announcement" | "material"
    target_id = Column(Integer, nullable=False, index=True)
    author_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, server_default=func.now(), index=True)

    course = relationship("Course")
    author = relationship("User")

class Material(Base):
    """A teacher-posted resource/multimedia post ("Material" in Google Classroom
    terms) - no due date, no grading, just reference content for students. Either an
    uploaded attachment, an external link, or both may be set (see
    app/materials/routes.py, which reuses app/upload/services.py the same way
    Assignment.attachment_url does)."""
    __tablename__ = "materials"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    attachment_url = Column(String, nullable=True)
    attachment_filename = Column(String, nullable=True)
    external_link = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    updated_at = Column(DateTime, nullable=True)

    course = relationship("Course")
    teacher = relationship("User")
