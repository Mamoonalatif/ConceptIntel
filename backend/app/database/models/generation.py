"""AI-generated content, generation jobs and daily generation quota usage."""
from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, Date, Text, UniqueConstraint, func
from sqlalchemy.orm import relationship
from app.database.connection import Base

class GeneratedContent(Base):
    """One AI-generated learning artifact (flashcard set, MCQ set, quiz, or study
    guide) tied to a single knowledge-graph concept - the Content Generation
    module. Nothing is visible to students until a teacher approves it (same
    review-gate pattern as GraphRevision/GraphEditProposal), per the proposal's
    "teachers can review, edit, and approve all AI-generated outputs" requirement.

    payload_json's shape depends on content_type - see
    app/content_generation/schemas.py for the exact structure of each:
    - "flashcard": {"cards": [{"front": ..., "back": ...}, ...]}
    - "mcq" / "quiz": {"questions": [{"question": ..., "options": [...], "correct_index": ..., "explanation": ...}, ...]}
    - "study_guide": {"summary": ..., "key_points": [...]}
    """
    __tablename__ = "generated_content"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), nullable=False, index=True)
    concept_node_id = Column(String, nullable=False, index=True)
    concept_name = Column(String, nullable=False)
    content_type = Column(String, nullable=False)  # "flashcard" | "mcq" | "quiz" | "study_guide"
    title = Column(String, nullable=False)
    payload_json = Column(Text, nullable=False)
    # Added after this table shipped, so nullable with a default rather than NOT NULL -
    # backfilled to "Medium" for existing rows by scripts/add_difficulty_column.py.
    # Matches the per-concept difficulty vocabulary the extraction prompt already
    # emits (app/content_processing/generation_service.py), so a concept's own difficulty
    # can seed the selector's default.
    difficulty = Column(String, nullable=False, default="Medium")  # "Easy" | "Medium" | "Hard"
    # How many retrieved course-material excerpts this item was generated from.
    # 0 means it came from the concept description alone (no material uploaded, or
    # nothing matched), which the review UI shows so a teacher knows how much to
    # scrutinise it. Also added post-ship - see scripts/add_difficulty_column.py.
    grounded_excerpts = Column(Integer, nullable=False, default=0)
    # The language the learner-facing text was written in. Stored rather than inferred
    # because the viewer needs it to read a card aloud in the right accent - a Spanish
    # card spoken by an English voice is worse than no audio at all for a language
    # course. Free text, since generation accepts any language the model can write.
    # Also added post-ship - see scripts/add_language_column.py.
    language = Column(String, nullable=False, default="English")
    # Which Course Learning Outcome this item was generated to support, chosen by the
    # teacher from the course catalog's CLO list at generation time (see the
    # "Link to CLO" dropdown in the Content Generation UI). Nullable - most content
    # generated before this field existed, and not every item needs one. Added
    # post-ship - see scripts/add_clo_and_rubric_columns.py.
    clo_id = Column(Integer, ForeignKey("clos.id"), nullable=True, index=True)

    status = Column(String, default="PendingReview", nullable=False)  # "PendingReview", "Approved", "Rejected"
    created_by_teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    reviewed_by_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    review_notes = Column(Text, nullable=True)

    created_at = Column(DateTime, server_default=func.now())

    course = relationship("Course")
    creator = relationship("User", foreign_keys=[created_by_teacher_id])

class ContentGenerationJob(Base):
    """One background content-generation request.

    WHY GENERATION IS A JOB AND NOT A REQUEST
    -----------------------------------------
    Generating a set is an LLM call with up to three validation retries; it routinely
    takes 30-90 seconds and can exceed a proxy's idle timeout. Holding an HTTP request
    open for that long means the teacher must sit and watch a spinner, a refresh loses
    the work, and a browser or gateway timeout destroys a set that was actually
    generated fine server-side.

    So the request now returns immediately with a job id, the work happens in the
    background, and the teacher is told through a notification when it lands. That
    also makes queueing several sets in a row possible, which is what building out a
    whole course actually looks like.

    request_json stores the original GenerateContentRequest so a failed job can be
    retried verbatim without the teacher re-entering anything.
    """
    __tablename__ = "content_generation_jobs"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    teacher_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)

    # "Queued" -> "Running" -> "Completed" | "Failed"
    status = Column(String, nullable=False, default="Queued", index=True)
    # Shown verbatim in the progress modal, so it reads as a step rather than a spinner:
    # "Finding relevant course material", "Writing 8 flashcards", ...
    stage = Column(String, nullable=True)

    concept_node_id = Column(String, nullable=True, index=True)
    concept_name = Column(String, nullable=True)
    content_type = Column(String, nullable=False)
    difficulty = Column(String, nullable=False, default="Medium")
    request_json = Column(Text, nullable=False, default="{}")

    # Set once the job succeeds; this is what the "View it" action links to.
    result_content_id = Column(Integer, ForeignKey("generated_content.id"), index=True, nullable=True)
    error_message = Column(Text, nullable=True)

    created_at = Column(DateTime, server_default=func.now(), index=True)
    completed_at = Column(DateTime, nullable=True)

    course = relationship("Course")
    teacher = relationship("User")
    result = relationship("GeneratedContent")

class DailyGenerationUsage(Base):
    """Per-user, per-calendar-day counter for token-spending 'Generate' actions
    (content generation, question-bank generation, game generation) - a blunt
    backstop against one account racking up LLM spend by clicking Generate
    repeatedly (see app/core/quota.py), not a precise token budget."""
    __tablename__ = "daily_generation_usage"
    __table_args__ = (
        UniqueConstraint("user_id", "usage_date", name="uq_user_usage_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    usage_date = Column(Date, nullable=False, index=True)
    count = Column(Integer, nullable=False, default=0)


# ── Outline structure (Chapter -> Topic) ─────────────────────────────────────
# The course outline's own chapter/topic skeleton. Keyed by catalog_id (like the
# concept graph) so every section of one catalog course shares one structure. It is
# the authority for the hierarchy: concepts are only ever generated UNDER a chapter
# and topic that exist here, so the generation step can never invent structure.
