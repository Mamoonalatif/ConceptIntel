"""Live quizzes, the question bank, exams and exam attempts."""
from sqlalchemy import Column, Integer, String, Float, ForeignKey, DateTime, Text, Boolean, UniqueConstraint, func
from sqlalchemy.orm import relationship
from app.config import settings
from app.database.connection import Base

class LiveQuizSession(Base):
    """A hosted, real-time quiz round that several people play at once.

    The whole point of this table is that live play needs SERVER-side state. Which
    question is currently on screen, and when it was pushed, cannot live in the host's
    browser: a host who refreshes mid-game would otherwise reset everyone, and a
    player who joins late would have no way to find out where the game is up to. Every
    connected client renders from this row.

    access_code is the join key - short, unambiguous and unique among LIVE sessions
    only, so codes can be recycled once a game ends rather than being burned forever.
    question_ids_json snapshots the questions at start time, so editing the bank
    mid-game cannot change the paper underneath the players.
    """
    __tablename__ = "live_quiz_sessions"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    host_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    access_code = Column(String, nullable=False, index=True)
    title = Column(String, nullable=False)
    question_ids_json = Column(Text, nullable=False, default="[]")

    # "waiting" (lobby) -> "question" (a question is live) -> "reveal" (answers shown)
    # -> ... -> "ended". Players poll/receive this and render accordingly.
    status = Column(String, nullable=False, default="waiting")
    current_index = Column(Integer, nullable=False, default=-1)  # -1 = not started
    # When the current question was pushed. The per-question countdown and the speed
    # bonus are both computed from this server timestamp, never the client's clock.
    question_started_at = Column(DateTime, nullable=True)
    seconds_per_question = Column(Integer, nullable=False, default=30)
    # Awards up to this many extra points for answering fastest, on top of the
    # question's own points. Set to 0 for a plain correctness-only game.
    speed_bonus_max = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime, server_default=func.now(), index=True)
    started_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)

    course = relationship("Course")
    host = relationship("User")

class LiveQuizParticipant(Base):
    """One player in a live session.

    nickname is what everyone else sees, so a student can stay anonymous on the
    leaderboard while still being linked to their account for progress. user_id is
    nullable to leave room for guest play, but every join today is authenticated.
    """
    __tablename__ = "live_quiz_participants"
    __table_args__ = (
        UniqueConstraint("session_id", "nickname", name="uq_live_session_nickname"),
    )

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("live_quiz_sessions.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    nickname = Column(String, nullable=False)
    score = Column(Float, nullable=False, default=0.0)
    correct_count = Column(Integer, nullable=False, default=0)
    joined_at = Column(DateTime, server_default=func.now())

    session = relationship("LiveQuizSession")
    user = relationship("User")

class LiveQuizAnswer(Base):
    """One player's answer to one live question.

    Stored per answer rather than aggregated onto the participant because the host
    view shows the distribution across options after each question ("which answer did
    people pick?"), and that is only reconstructable if individual responses are kept.
    The unique constraint is what makes a double-submit harmless.
    """
    __tablename__ = "live_quiz_answers"
    __table_args__ = (
        UniqueConstraint("session_id", "participant_id", "question_index", name="uq_live_answer_once"),
    )

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("live_quiz_sessions.id"), nullable=False, index=True)
    participant_id = Column(Integer, ForeignKey("live_quiz_participants.id"), nullable=False, index=True)
    question_index = Column(Integer, nullable=False)
    question_id = Column(Integer, ForeignKey("question_bank_items.id"), index=True, nullable=False)
    response_json = Column(Text, nullable=True)
    correct = Column(Boolean, nullable=False, default=False)
    points_awarded = Column(Float, nullable=False, default=0.0)
    # Seconds between the question being pushed and this answer arriving - drives the
    # speed bonus and the "how fast was the room" readout.
    answered_in_seconds = Column(Float, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

class QuestionBankItem(Base):
    """One reusable question, independent of any single quiz - the exam builder's
    unit of currency.

    WHY A BANK RATHER THAN MORE GeneratedContent
    --------------------------------------------
    GeneratedContent stores a whole *set* as one JSON blob tied to one concept. That
    is right for "here are 8 flashcards on Limits", but wrong for building an exam:
    an exam pulls individual questions from many concepts, reuses the same question
    across terms, and needs per-question settings (points, a time limit). Those are
    properties of a question, not of a set, so questions get their own rows.

    question_type drives both the payload shape and the grading rule
    (app/question_bank/service.py owns both):
      single_choice - {"options": [...], "correct_index": n}
      multi_select  - {"options": [...], "correct_indices": [n, ...]}
      true_false    - {"correct": true|false}
      fill_blank    - {"accepted": ["...", "..."], "case_sensitive": false}
      matching      - {"pairs": [{"left": "...", "right": "..."}, ...]}

    Concepts are referenced by node id + denormalized name, never a FK, because they
    live in Neo4j (same convention as ConceptMastery/GeneratedContent).
    """
    __tablename__ = "question_bank_items"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), nullable=True, index=True)
    concept_node_id = Column(String, nullable=True, index=True)
    concept_name = Column(String, nullable=True)
    # Which Course Learning Outcome this question assesses, if any - feeds
    # CLOAttainment (and, via CLOPLOMap, PLOAttainment) when an exam containing
    # this question is graded. Optional: a question can grade normally without one.
    clo_id = Column(Integer, ForeignKey("clos.id"), nullable=True, index=True)

    question_type = Column(String, nullable=False, index=True)  # see docstring for the five shapes
    prompt = Column(Text, nullable=False)
    payload_json = Column(Text, nullable=False)  # type-specific answer data
    explanation = Column(Text, nullable=True)
    difficulty = Column(String, nullable=False, default="Medium")  # "Easy" | "Medium" | "Hard"
    points = Column(Integer, nullable=False, default=1)
    # Per-question countdown, in seconds. Null means "no limit for this question";
    # an exam-wide limit is stored on Exam instead.
    time_limit_seconds = Column(Integer, nullable=True)

    # "generated" (AI), "imported" (lifted out of a GeneratedContent set), "manual".
    source = Column(String, nullable=False, default="generated")
    source_content_id = Column(Integer, ForeignKey("generated_content.id"), index=True, nullable=True)
    status = Column(String, nullable=False, default="Approved")  # "Approved" | "PendingReview" | "Retired"
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)

    course = relationship("Course")
    creator = relationship("User", foreign_keys=[created_by_id])

class Exam(Base):
    """A teacher-assembled assessment drawn from the question bank, with the delivery
    settings that make it an exam rather than a practice set.

    question_ids_json holds an ordered list of QuestionBankItem ids rather than a join
    table: order is part of the exam, the list is short, and it is only ever read as a
    whole. A question deleted from the bank is skipped at delivery time rather than
    cascading - retiring a question should never silently shorten a live exam without
    the teacher noticing, so the exam reports the discrepancy instead.
    """
    __tablename__ = "exams"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    question_ids_json = Column(Text, nullable=False, default="[]")

    # ── delivery settings ──
    time_limit_seconds = Column(Integer, nullable=True)     # whole-exam limit; null = untimed
    shuffle_questions = Column(Boolean, nullable=False, default=True)
    shuffle_options = Column(Boolean, nullable=False, default=True)
    max_attempts = Column(Integer, nullable=False, default=1)   # 0 = unlimited
    pass_mark = Column(Float, nullable=False, default=50.0)     # percentage
    # Whether a student sees which questions they got wrong, and the explanations,
    # after submitting. Off for a real assessment, on for practice.
    show_answers_after = Column(Boolean, nullable=False, default=True)

    # Optional availability window shown on the calendar and used for reminders.
    # Informational for now: attempts are still gated by status, not by these times.
    opens_at = Column(DateTime, nullable=True)
    closes_at = Column(DateTime, nullable=True)
    status = Column(String, nullable=False, default="Draft")  # "Draft" | "Published" | "Closed"
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    course = relationship("Course")
    creator = relationship("User", foreign_keys=[created_by_id])

class ExamAttempt(Base):
    """One student's sitting of an Exam.

    responses_json stores the raw submitted answer per question keyed by question id,
    so a regrade after a corrected answer key is possible without asking students to
    re-sit. started_at exists so a timed exam can be enforced against the server's
    clock rather than the client's.
    """
    __tablename__ = "exam_attempts"

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    attempt_number = Column(Integer, nullable=False, default=1)

    question_order_json = Column(Text, nullable=False, default="[]")  # ids in the order served
    responses_json = Column(Text, nullable=True)     # {question_id: raw response}
    score = Column(Float, nullable=True)             # percentage, null until submitted
    points_earned = Column(Float, nullable=True)
    points_possible = Column(Float, nullable=True)
    passed = Column(Boolean, nullable=True)

    started_at = Column(DateTime, server_default=func.now())
    submitted_at = Column(DateTime, nullable=True)

    exam = relationship("Exam")
    student = relationship("User")
