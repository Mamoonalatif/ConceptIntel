"""Gamification: generated games and plays, badges, student points and the points ledger."""
from sqlalchemy import Column, Integer, String, Float, ForeignKey, DateTime, Date, Text, UniqueConstraint, func
from sqlalchemy.orm import relationship
from app.database.connection import Base

class GeneratedGame(Base):
    """A self-contained, playable HTML mini-game teaching one knowledge-graph
    concept - the interactive half of the Gamification module. A student picks a
    concept, the model authors a complete standalone page, and it is served to a
    new browser tab from app/gamification/game_routes.py.

    Stored rather than regenerated per play for three reasons: authoring a whole
    page is the most expensive generation call in the project, a student
    replaying a game should get the same game, and a stored page can be
    inspected by a teacher after the fact.

    html_source holds an ENTIRE standalone document (doctype through </html>)
    with all CSS and JS inlined - it must not reference any external asset,
    because it is served from a sandboxed endpoint with a restrictive CSP.
    Concepts are referenced by node id + denormalized name, never a FK, since
    they live in Neo4j (same convention as ConceptMastery/GeneratedContent).
    """
    __tablename__ = "generated_games"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), nullable=False, index=True)
    concept_node_id = Column(String, nullable=False, index=True)
    concept_name = Column(String, nullable=False)
    title = Column(String, nullable=False)
    game_kind = Column(String, nullable=True)  # model's own label for what it built, e.g. "matching", "quiz-runner"
    difficulty = Column(String, nullable=False, default="Medium")  # "Easy" | "Medium" | "Hard"
    html_source = Column(Text, nullable=False)  # complete standalone document, all assets inlined
    created_by_student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)

    course = relationship("Course")
    creator = relationship("User", foreign_keys=[created_by_student_id])

class GamePlay(Base):
    """One student's completed play of a GeneratedGame. Mirrors QuizAttempt so a
    game can feed ConceptMastery as observation evidence exactly like a quiz
    does - the game page reports its own score back via the play endpoint."""
    __tablename__ = "game_plays"

    id = Column(Integer, primary_key=True, index=True)
    game_id = Column(Integer, ForeignKey("generated_games.id"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    score = Column(Float, nullable=False)  # 0-100, self-reported by the game page
    completed_at = Column(DateTime, server_default=func.now())

    game = relationship("GeneratedGame")
    student = relationship("User")

class Badge(Base):
    """A fixed, seeded catalog of achievements (see app/gamification/seed.py) -
    deliberately rule-based rather than AI-generated, since a rewards system needs
    to be fair and deterministic, not subject to LLM variance. `code` is the stable
    identifier the awarding logic (app/gamification/service.py) checks against."""
    __tablename__ = "badges"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String, unique=True, nullable=False, index=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=False)
    icon = Column(String, nullable=False)  # emoji, kept simple - no icon asset pipeline needed
    points_reward = Column(Integer, default=0, nullable=False)

class StudentBadge(Base):
    """One student earning one badge, once. course_id is null for badges that are
    student-wide (e.g. a login/activity streak) rather than tied to a single
    course's concepts."""
    __tablename__ = "student_badges"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    badge_id = Column(Integer, ForeignKey("badges.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=True, index=True)
    earned_at = Column(DateTime, server_default=func.now())

    student = relationship("User")
    badge = relationship("Badge")

class StudentPoints(Base):
    """Running points total + activity streak for one student in one course - the
    data a leaderboard and streak-based badges read from. Updated by
    app/gamification/service.py.award_points, called whenever a quiz is completed
    or an assignment is graded (see content_generation/routes.py, assignments/routes.py)."""
    __tablename__ = "student_points"
    __table_args__ = (
        UniqueConstraint("student_id", "course_id", name="uq_student_points_course"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    total_points = Column(Integer, default=0, nullable=False)
    current_streak_days = Column(Integer, default=0, nullable=False)
    longest_streak_days = Column(Integer, default=0, nullable=False)
    last_activity_date = Column(Date, nullable=True)

    student = relationship("User")
    course = relationship("Course")

class PointsLedgerEntry(Base):
    """Audit trail of every points award - one row per event, so a student can see
    *why* they have the points they have, not just the running total."""
    __tablename__ = "points_ledger"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    points = Column(Integer, nullable=False)
    reason = Column(String, nullable=False)
    source_type = Column(String, nullable=False)  # "assignment" | "quiz" | "streak" | "badge"
    source_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
