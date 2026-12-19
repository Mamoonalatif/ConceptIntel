# SQLAlchemy ORM models: one class per database table (users, courses, content, graph jobs, assessments, outcomes...).
# Tables are created from these classes at startup via Base.metadata.create_all (see main.py).
"""ORM models package: one class per database table, grouped by feature area.

Every submodule is imported here so Base.metadata contains every table and
string-based relationship() targets resolve. All public names are re-exported
so `from app.database.models import X` keeps working.
"""
from sqlalchemy import Column, Integer, String, Float, ForeignKey, DateTime, Date, Text, Boolean, UniqueConstraint, func
from sqlalchemy.orm import relationship, backref
from pgvector.sqlalchemy import Vector
from app.config import settings
from app.database.connection import Base
from app.database.models.users import (
    User,
    PasswordResetToken,
    EmailVerificationToken,
    TeacherRequest,
)
from app.database.models.courses import (
    Program,
    CourseCatalog,
    Course,
    Enrollment,
    CourseSchedule,
    ScheduleSession,
    ProgramCoordinatorAssignment,
    CourseCoordinatorAssignment,
    Meeting,
    Announcement,
    Comment,
    Material,
)
from app.database.models.content import (
    UploadedFile,
    ContentChunk,
    OutlineChapter,
    OutlineTopic,
    FileChapterSegment,
    LectureNote,
)
from app.database.models.assignments import (
    Assignment,
    AssignmentSubmission,
    Rubric,
    RubricCriterion,
    RubricLevel,
    RubricTemplate,
)
from app.database.models.notifications import (
    Notification,
    NotificationPreference,
    ReminderSent,
    CourseAutomationSettings,
)
from app.database.models.chat import (
    ChatConversation,
    ChatMessage,
)
from app.database.models.mastery import (
    ConceptMastery,
    MasteryEvidence,
    QuizAttempt,
    StudyCardState,
    StudySession,
)
from app.database.models.generation import (
    GeneratedContent,
    ContentGenerationJob,
    DailyGenerationUsage,
)
from app.database.models.assessment import (
    LiveQuizSession,
    LiveQuizParticipant,
    LiveQuizAnswer,
    QuestionBankItem,
    Exam,
    ExamAttempt,
)
from app.database.models.gamification import (
    GeneratedGame,
    GamePlay,
    Badge,
    StudentBadge,
    StudentPoints,
    PointsLedgerEntry,
)
from app.database.models.graph import (
    GraphBuildJob,
    GraphBuildJobChapter,
    GraphRevision,
    GraphEditProposal,
)
from app.database.models.outcomes import (
    OutcomeChangeRequest,
    GraduateAttribute,
    PLO,
    PLOGAMap,
    CLO,
    CLOPLOMap,
    ConceptCLOMap,
    CLOAttainment,
    CLOAttainmentEvidence,
    PLOAttainment,
)
