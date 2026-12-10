"""Adaptive learning: per-concept mastery, evidence, quiz attempts and spaced-repetition study state."""
from sqlalchemy import Column, Integer, String, Float, ForeignKey, DateTime, Text, UniqueConstraint, func
from sqlalchemy.orm import relationship
from app.database.connection import Base

class ConceptMastery(Base):
    """Per-student, per-concept mastery score (0-100) - the shared observation signal
    that Assignment Evaluation grading writes into, and that Gamification/Analytics/
    the Adaptive Engine read from. Concepts live in Neo4j (see
    knowledge_graph/services.py build_node_id), not as a SQL table, so
    concept_node_id is that same deterministic string id rather than a foreign key -
    concept_name is denormalized alongside it purely so callers can render/sort
    without a graph round-trip.

    mastery_score is a running average of every graded evidence signal
    (evidence_count tracks how many), not just the latest one - one weak assignment
    shouldn't erase several strong quizzes, and vice versa. See
    app/mastery/service.py record_evidence for the update math."""
    __tablename__ = "concept_mastery"
    __table_args__ = (
        UniqueConstraint("student_id", "catalog_id", "concept_node_id", name="uq_student_concept_mastery"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), nullable=False, index=True)
    concept_node_id = Column(String, nullable=False, index=True)
    concept_name = Column(String, nullable=False)
    mastery_score = Column(Float, default=0.0, nullable=False)
    evidence_count = Column(Integer, default=0, nullable=False)
    last_updated = Column(DateTime, server_default=func.now(), onupdate=func.now())

    student = relationship("User")
    course = relationship("Course")

class MasteryEvidence(Base):
    """Audit trail of exactly what fed each mastery update - one row per grading
    event, e.g. "assignment #12 -> concept 'derivatives' -> scored 72/100". Kept
    separate from ConceptMastery (which only holds the current rolled-up score) so
    the Adaptive Engine and Analytics Dashboard can show *why* a score is what it is,
    not just the number."""
    __tablename__ = "mastery_evidence"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    concept_node_id = Column(String, nullable=False, index=True)
    concept_name = Column(String, nullable=False)
    source_type = Column(String, nullable=False)  # "assignment" | "quiz"
    source_id = Column(Integer, nullable=False)  # AssignmentSubmission.id or (future) quiz attempt id
    score = Column(Float, nullable=False)  # 0-100 for this concept, this one signal
    created_at = Column(DateTime, server_default=func.now(), index=True)

    student = relationship("User")
    course = relationship("Course")

class QuizAttempt(Base):
    """One student's attempt at a "quiz"/"mcq" GeneratedContent item. Scoring is
    purely mechanical (compare selected_index to the stored correct_index - no AI
    call needed, so this is instant and free) - the resulting score feeds
    ConceptMastery via app/mastery/service.py, same as Assignment Evaluation does."""
    __tablename__ = "quiz_attempts"

    id = Column(Integer, primary_key=True, index=True)
    content_id = Column(Integer, ForeignKey("generated_content.id"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    answers_json = Column(Text, nullable=False)  # list[int] - selected option index per question, in order
    score = Column(Float, nullable=False)  # 0-100
    completed_at = Column(DateTime, server_default=func.now())

    content = relationship("GeneratedContent")
    student = relationship("User")

class StudyCardState(Base):
    """One student's spaced-repetition state for ONE item inside a GeneratedContent
    payload - the engine behind the "Learn" study mode.

    Scheduling is a Leitner box system, deliberately, rather than SM-2/Anki-style
    interval math: boxes are trivial to explain to a student ("you got it wrong, it
    goes back to box 1"), need no per-card ease factor, and behave sensibly when a
    student does one burst of study a week before an exam - which is the actual usage
    pattern here. Box 0 = brand new, box 5 = well known. A correct answer promotes one
    box, a wrong answer drops it straight back to 0.

    The item is addressed by (content_id, item_index) rather than a foreign key,
    because payload items are positions inside a JSON blob, not rows. If a teacher
    edits an item the index is preserved; if they delete one, the orphaned state row
    is harmless and is filtered out when the queue is built.
    """
    __tablename__ = "study_card_states"
    __table_args__ = (
        UniqueConstraint("student_id", "content_id", "item_index", name="uq_student_content_card"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    content_id = Column(Integer, ForeignKey("generated_content.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    item_index = Column(Integer, nullable=False)  # position within payload cards/questions
    box = Column(Integer, nullable=False, default=0)  # 0 (new/failed) .. 5 (mastered)
    correct_streak = Column(Integer, nullable=False, default=0)
    times_seen = Column(Integer, nullable=False, default=0)
    times_correct = Column(Integer, nullable=False, default=0)
    # When this card becomes eligible again. Nullable so a brand-new card is always due.
    due_at = Column(DateTime, nullable=True, index=True)
    last_seen_at = Column(DateTime, nullable=True)

    student = relationship("User")
    content = relationship("GeneratedContent")

class StudySession(Base):
    """A completed run of one study mode, kept so practice shows up in analytics
    alongside quizzes and games rather than vanishing.

    mode is the study mode played: "learn" | "test" | "match". Scores from test and
    match feed ConceptMastery through mastery_service exactly as a quiz attempt does;
    "learn" is self-paced drilling and records progress without a single headline
    score, so its score column holds the session's accuracy percentage.
    """
    __tablename__ = "study_sessions"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    content_id = Column(Integer, ForeignKey("generated_content.id"), nullable=True, index=True)
    concept_node_id = Column(String, nullable=True, index=True)
    concept_name = Column(String, nullable=True)
    mode = Column(String, nullable=False)  # "learn" | "test" | "match"
    score = Column(Float, nullable=False)  # 0-100 accuracy for this session
    items_total = Column(Integer, nullable=False, default=0)
    items_correct = Column(Integer, nullable=False, default=0)
    duration_seconds = Column(Integer, nullable=True)  # match mode is timed; null elsewhere
    created_at = Column(DateTime, server_default=func.now(), index=True)

    student = relationship("User")
