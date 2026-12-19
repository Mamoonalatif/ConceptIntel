"""Assignments, student submissions and grading rubrics (Rubric / RubricCriterion / RubricLevel)."""
from sqlalchemy import Column, Integer, String, Float, ForeignKey, DateTime, Text, Boolean, UniqueConstraint, func
from sqlalchemy.orm import relationship, backref
from app.database.connection import Base

class Assignment(Base):
    """A teacher-posted assignment ("Classwork" in Google Classroom terms) with an
    optional due date, point value, and reference attachment. Submissions live in
    AssignmentSubmission, including the grade/feedback fields AI evaluation writes
    (see app/assignments/routes.py grade_submission / grading_service.py)."""
    __tablename__ = "assignments"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    due_date = Column(DateTime, nullable=True)
    points = Column(Integer, nullable=True)
    # Teacher's own reference material for the assignment (instructions, template) -
    # distinct from what students submit back (see AssignmentSubmission.file_url).
    attachment_url = Column(String, nullable=True)
    attachment_filename = Column(String, nullable=True)
    # Set when this assignment was created from an AI-generated, concept-grounded
    # draft (see content_generation/routes.py create_assignment_from_content) -
    # null for a plain manually-created assignment. Same convention as
    # GeneratedContent.concept_node_id/concept_name; kept here too (rather than
    # only on the now-approved GeneratedContent row) so the concept origin survives
    # for the assignment's whole lifetime, not just until approval.
    concept_node_id = Column(String, nullable=True)
    concept_name = Column(String, nullable=True)
    # The AI-drafted GeneratedContent row (content_type="assignment") this was
    # created from, if any - null for a plain manually-created assignment. This is
    # the ONLY reliable way to answer "has this draft already become a real
    # assignment?" - GeneratedContent.status alone can't: it's also set to
    # "Approved" by create_assignment_from_content itself, so a draft whose
    # Assignment creation partially failed, or that was marked Approved by an
    # older code path before this link existed, looked identical to one that
    # genuinely has an Assignment - the frontend's Create Assignment button then
    # hid itself based on that status with no way back in, even though nothing
    # had actually been created. See content_generation/routes.py
    # create_assignment_from_content, which is also now idempotent against this.
    source_content_id = Column(Integer, ForeignKey("generated_content.id"), nullable=True, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    updated_at = Column(DateTime, nullable=True)

    course = relationship("Course")
    teacher = relationship("User")
    submissions = relationship("AssignmentSubmission", back_populates="assignment", cascade="all, delete-orphan")

class AssignmentSubmission(Base):
    """A single student's submission for an assignment. Resubmitting before the
    teacher grades it overwrites the file/timestamp in place (one row per student)."""
    __tablename__ = "assignment_submissions"
    __table_args__ = (
        UniqueConstraint("assignment_id", "student_id", name="uq_assignment_student_submission"),
    )

    id = Column(Integer, primary_key=True, index=True)
    assignment_id = Column(Integer, ForeignKey("assignments.id"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    # A submission is EITHER an uploaded file (file_url/file_filename) OR typed text
    # (text_body) - never both, so the file columns are nullable.
    file_url = Column(String, nullable=True)
    file_filename = Column(String, nullable=True)
    # The student's typed answer (Google-Classroom-style text box). When set, this IS the
    # submission body: grading, similarity and mastery evidence read it directly.
    text_body = Column(Text, nullable=True)
    submitted_at = Column(DateTime, server_default=func.now())
    is_late = Column(Boolean, default=False, nullable=False)
    # Left nullable for the (separate) Assignment Evaluation module to populate.
    grade = Column(Float, nullable=True)
    feedback = Column(Text, nullable=True)
    # Per-criterion breakdown from the assignment's Rubric, if one exists at grading
    # time - [{"criterion_id": ..., "title": ..., "score": ..., "max_points": ...,
    # "clo_id": ..., "feedback": ...}, ...]. Null for a submission graded before a
    # rubric existed, or when the assignment has none - the UI falls back to the
    # plain overall grade/feedback in that case. Added post-ship, so nullable - see
    # scripts/add_clo_and_rubric_columns.py.
    rubric_scores_json = Column(Text, nullable=True)
    # Review gate for an AI grade, mirroring GraphRevision/GeneratedContent
    # elsewhere in this app: "Ungraded" (never graded) -> "PendingReview" (AI has
    # produced grade/feedback above, but they are a proposal only - not yet shown
    # to the student, no CLOAttainment/mastery/notification side effects run yet)
    # -> "Approved" (teacher approved as-is, or a manual override - now visible to
    # the student, side effects have run). See app/assignments/routes.py
    # grade_submission / approve_grade / reject_grade / override_grade.
    grade_status = Column(String, nullable=False, default="Ungraded")
    # Single-flight guard against a double "Grade"/"Re-grade" click (or a slow
    # request's retry) running two AI grading passes concurrently, which would
    # double-count CLOAttainment/mastery evidence. Set to the current time at the
    # start of grade_submission via an atomic conditional UPDATE, cleared in a
    # finally block - a stale lock older than GRADING_LOCK_TIMEOUT_SECONDS
    # (routes.py) is treated as abandoned (e.g. the process crashed mid-grade)
    # rather than wedging the submission un-gradeable forever.
    grading_locked_at = Column(DateTime, nullable=True)
    # The full raw AI grading result (overall_feedback, concept_scores,
    # criterion_scores incl. level_id/level_label) as JSON - the only place
    # concept_scores survive between grade_submission (computes them) and
    # approve_grade (needs them to record ConceptMastery evidence, which only
    # happens on approval, not at grading time). Present only while
    # grade_status="PendingReview"; cleared back to null on approve or reject.
    pending_result_json = Column(Text, nullable=True)
    # Plain text extracted from the submitted file, cached so similarity checks do not
    # re-run text extraction/OCR for every comparison (see similarity_service.py).
    extracted_text = Column(Text, nullable=True)
    # Similar-assignment report: {"level": "none|low|medium|high", "max_score": 0-1,
    # "matches": [{"student_name", "score", "same_assignment", ...}]} - teacher-only.
    similarity_json = Column(Text, nullable=True)
    # Misconceptions the AI found in this submission, copied from the grading result
    # when the grade is approved: [{"concept_name", "misconception", "correction"}].
    misconceptions_json = Column(Text, nullable=True)
    # Viva record the teacher keeps for this submission: {"questions": [{question, listen_for}], "marks", "max_marks", "notes", "held"}.
    viva_json = Column(Text, nullable=True)

    assignment = relationship("Assignment", back_populates="submissions")
    student = relationship("User")

class Rubric(Base):
    """One grading rubric, one per Assignment - shared across every student's
    submission in that class (grading always reads THIS row, never a per-student
    copy). AI-drafted from the assignment brief + the course's own RAG-retrieved
    material (see app/assignments/rubric_service.py), then shown to the teacher at
    assignment-creation time to edit/approve before it's used for grading."""
    __tablename__ = "rubrics"

    id = Column(Integer, primary_key=True, index=True)
    assignment_id = Column(Integer, ForeignKey("assignments.id"), nullable=False, unique=True, index=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    # "Draft" (AI-generated, not yet reviewed) | "Published" (teacher approved/edited -
    # this is the version grading uses). Mirrors the review-gate pattern used by
    # GraphRevision/GeneratedContent elsewhere in this app.
    status = Column(String, nullable=False, default="Draft")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    assignment = relationship("Assignment", backref=backref("rubric", uselist=False, cascade="all, delete-orphan"), uselist=False)
    criteria = relationship(
        "RubricCriterion", back_populates="rubric",
        cascade="all, delete-orphan", order_by="RubricCriterion.order_index",
    )

class RubricCriterion(Base):
    """One row of a Rubric - what is being graded, out of how many points, and
    (optionally) which CLO it is evidence for. A criterion with no clo_id still
    grades normally, it just doesn't roll into CLO attainment."""
    __tablename__ = "rubric_criteria"

    id = Column(Integer, primary_key=True, index=True)
    rubric_id = Column(Integer, ForeignKey("rubrics.id"), nullable=False, index=True)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    max_points = Column(Float, nullable=False, default=10.0)
    clo_id = Column(Integer, ForeignKey("clos.id"), nullable=True, index=True)
    order_index = Column(Integer, nullable=False, default=0)

    rubric = relationship("Rubric", back_populates="criteria")
    clo = relationship("CLO")
    levels = relationship(
        "RubricLevel", back_populates="criterion",
        cascade="all, delete-orphan", order_by="RubricLevel.order_index.desc()",
    )

class RubricLevel(Base):
    """One performance level of an analytic rubric criterion (e.g. "Excellent" /
    "Good" / "Fair" / "Poor"), each with its own fixed point value and a
    description of what earns it - the standard grading-rubric grid, rather than
    a criterion being just a single free-form point count. Grading (see
    grading_service.py) picks ONE level per criterion for a submission; the
    awarded points always come from THIS row's `points`, never a number the AI
    invents - the rubric is the single source of truth for what every point on
    it is worth, the same way a human grader picks a cell in a rubric grid
    instead of free-typing a score."""
    __tablename__ = "rubric_levels"

    id = Column(Integer, primary_key=True, index=True)
    criterion_id = Column(Integer, ForeignKey("rubric_criteria.id"), nullable=False, index=True)
    label = Column(String, nullable=False)  # e.g. "Excellent", "Good", "Fair", "Poor"
    points = Column(Float, nullable=False)
    description = Column(Text, nullable=True)  # what a submission must do to earn this level
    # Highest level first (see the relationship's order_by above) - matches how a
    # rubric grid reads left-to-right / best-to-worst.
    order_index = Column(Integer, nullable=False, default=0)

    criterion = relationship("RubricCriterion", back_populates="levels")


class RubricTemplate(Base):
    """A teacher's reusable rubric: a named list of detailed criteria (each with performance levels) that is applied to the
    assignments and quizzes they generate. criteria_json holds [{title, description, max_points, levels: [{label, points,
    description}]}]. A template flagged as default for a kind is used when the teacher does not pick one."""
    __tablename__ = "rubric_templates"

    id = Column(Integer, primary_key=True, index=True)
    teacher_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    applies_to = Column(String, nullable=False, default="both")  # assignment | quiz | both
    criteria_json = Column(Text, nullable=False, default="[]")
    default_for_assignment = Column(Boolean, nullable=False, default=False)
    default_for_quiz = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
