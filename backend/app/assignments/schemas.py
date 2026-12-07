# Pydantic request/response models for assignments, submissions, rubrics and grade review.
from datetime import datetime
from typing import Optional
from pydantic import BaseModel


class SubmissionSummary(BaseModel):
    """A student's own submission as shown on the assignment (grade hidden until approved)."""
    id: int
    # Exactly one of file_filename / text_body is set (uploaded file vs typed answer).
    file_filename: Optional[str] = None
    text_body: Optional[str] = None
    submitted_at: datetime
    is_late: bool
    grade: Optional[float] = None
    feedback: Optional[str] = None
    # "Ungraded" | "PendingReview" | "Approved" - see AssignmentSubmission.grade_status.
    # A student's own SubmissionSummary always has grade/feedback nulled out unless
    # this is "Approved" (see app/assignments/routes.py _student_facing_submission) -
    # the AI's proposal is only shown here after a teacher approves it.
    grade_status: str = "Ungraded"
    # Misconceptions the AI found, shown to the student only once the grade is approved.
    misconceptions: Optional[list[dict]] = None
    # Approved grades only: per-criterion rubric breakdown, and per-concept scores with
    # the approved study material to revise - what the student's feedback panel shows.
    rubric_scores: Optional[list[dict]] = None
    concept_feedback: Optional[list[dict]] = None

    class Config:
        from_attributes = True


class AssignmentResponse(BaseModel):
    """An assignment as returned to the client; my_submission/submission_count depend on the viewer's role."""
    id: int
    course_id: int
    teacher_id: int
    teacher_name: Optional[str] = None
    title: str
    description: Optional[str] = None
    due_date: Optional[datetime] = None
    points: Optional[int] = None
    attachment_filename: Optional[str] = None
    # Set when this assignment was created from an AI-generated, concept-grounded
    # draft (see content_generation/routes.py create_assignment_from_content) -
    # null for a plain manually-created assignment.
    concept_node_id: Optional[str] = None
    concept_name: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    # Populated only for the requesting student - their own submission, if any.
    my_submission: Optional[SubmissionSummary] = None
    # Populated only for the teacher/oversight roles - count of student submissions.
    submission_count: Optional[int] = None
    # Teacher-only roll-up behind the Classwork status chips (see _status_counts).
    enrolled_count: Optional[int] = None
    missing_count: Optional[int] = None
    late_count: Optional[int] = None
    to_review_count: Optional[int] = None
    graded_count: Optional[int] = None

    class Config:
        from_attributes = True


class AssignmentUpdate(BaseModel):
    """Partial update of an assignment's editable fields (only those sent are changed)."""
    title: Optional[str] = None
    description: Optional[str] = None
    due_date: Optional[datetime] = None
    points: Optional[int] = None
    concept_node_id: Optional[str] = None
    concept_name: Optional[str] = None
    # True clears the due date (None above means "not sent").
    clear_due_date: bool = False


class ReassignRequest(BaseModel):
    """Teacher reassigns: new deadline for the class, plus optionally reopening some
    students' already-returned work so they can revise and resubmit."""
    due_date: datetime
    reopen_student_ids: list[int] = []


class RosterEntry(BaseModel):
    """One enrolled student's standing on an assignment, for the teacher's status board.
    status: Missing | Submitted | Late | Graded (Graded = grade approved and returned)."""
    student_id: int
    student_name: Optional[str] = None
    student_email: Optional[str] = None
    status: str
    submission: Optional["SubmissionResponse"] = None


class ManualGradeUpdate(BaseModel):
    """Lets a teacher override/finalize a grade directly - an explicit human
    decision, so it is applied immediately (grade_status="Approved") with no
    further gate, same as approve_grade below."""
    grade: float
    feedback: str


class RubricCriterionScoreOut(BaseModel):
    """One criterion's result from an AI grading pass - part of a submission's
    rubric_scores. level_id/level_label are set only when the criterion has
    performance levels and the AI picked one (see grading_service.py); a
    criterion with no levels defined is still scored free-form (points_earned
    alone) for backward compatibility with rubrics created before levels existed."""
    criterion_id: int
    title: str
    points_earned: float
    max_points: float
    clo_id: Optional[int] = None
    feedback: str
    level_id: Optional[int] = None
    level_label: Optional[str] = None


class SubmissionResponse(BaseModel):
    """A submission as seen by staff: student info, grade, feedback and rubric breakdown."""
    id: int
    assignment_id: int
    student_id: int
    student_name: Optional[str] = None
    student_email: Optional[str] = None
    file_filename: Optional[str] = None
    text_body: Optional[str] = None
    submitted_at: datetime
    is_late: bool
    grade: Optional[float] = None
    feedback: Optional[str] = None
    # Per-criterion breakdown from the assignment's rubric, if one exists and was
    # used for this grading pass - see RubricCriterionScoreOut. None otherwise.
    rubric_scores: Optional[list[dict]] = None
    grade_status: str = "Ungraded"
    # Similar-assignment report (teacher-only): {"level", "max_score", "matches": [...]}.
    similarity: Optional[dict] = None
    # AI-detected misconceptions: from the approved grade, or the pending AI draft.
    misconceptions: Optional[list[dict]] = None

    class Config:
        from_attributes = True


class MisconceptionGroupOut(BaseModel):
    """One concept's misconceptions aggregated across the class, for the teacher's
    "common misconceptions" panel."""
    concept_name: str
    count: int
    examples: list[dict]


class RubricLevelIn(BaseModel):
    """A performance level as the teacher edits/saves it - id present when
    editing an existing level, None for a brand-new row (same convention as
    RubricCriterionIn.id)."""
    id: Optional[int] = None
    label: str
    points: float
    description: Optional[str] = None


class RubricCriterionIn(BaseModel):
    """A criterion as the teacher edits/saves it - id is present when editing an
    existing criterion (from a generated draft or a previous save) so the PUT can
    tell "keep this one" from "this is new", None for a brand-new row."""
    id: Optional[int] = None
    title: str
    description: Optional[str] = None
    max_points: float
    clo_id: Optional[int] = None
    # The performance-level grid for this criterion (e.g. Excellent/Good/Fair/
    # Poor). May be empty for a plain criterion with no levels (grading then
    # falls back to a free-form 0-max_points score) - not required, but the AI
    # draft (see rubric_service.py) always fills this in by default.
    levels: list[RubricLevelIn] = []


class RubricSaveRequest(BaseModel):
    """Full replace of an assignment's rubric criteria - the teacher's save after
    generating/editing a draft. Publishing (status='Published') is what grading
    actually reads; a still-Draft rubric is not yet used to grade. Publishing
    also enforces that criteria sum to the assignment's point value - see
    app/assignments/routes.py save_rubric."""
    criteria: list[RubricCriterionIn]
    status: str = "Published"  # "Draft" | "Published"


class RubricLevelOut(BaseModel):
    """A saved performance level of a rubric criterion, as returned to the client."""
    id: int
    label: str
    points: float
    description: Optional[str] = None
    order_index: int

    class Config:
        from_attributes = True


class RubricCriterionOut(BaseModel):
    """A saved rubric criterion with its CLO code and levels."""
    id: int
    title: str
    description: Optional[str] = None
    max_points: float
    clo_id: Optional[int] = None
    clo_code: Optional[str] = None
    order_index: int
    levels: list[RubricLevelOut] = []

    class Config:
        from_attributes = True


class RubricOut(BaseModel):
    """A whole rubric: status, criteria and total points."""
    id: int
    assignment_id: int
    status: str
    criteria: list[RubricCriterionOut]
    total_points: float
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class GradeApproveRequest(BaseModel):
    """Optional edits the teacher makes before approving a PendingReview AI
    grade - the same "review, edit, approve" pattern as every other AI output in
    this app. Omitting a field keeps the AI's own value for it.

    criterion_levels: [{"criterion_id": ..., "level_id": ...}, ...] - overrides
    which level the AI picked for one or more criteria (only meaningful for
    criteria that have levels defined). Points/overall_grade are recomputed
    server-side from the chosen levels, never taken from the client directly -
    same "never trust a point value that didn't come from the rubric itself"
    rule as AI grading.
    """
    criterion_levels: Optional[list[dict]] = None
    overall_feedback: Optional[str] = None


RosterEntry.model_rebuild()
