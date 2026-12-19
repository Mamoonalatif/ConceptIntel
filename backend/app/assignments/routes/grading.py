"""AI grading and the teacher review gate: grade -> (override | approve | reject).

Endpoints (all under the /courses prefix):
- POST  /{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade         - run AI grading (result is PendingReview)
- PATCH /{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade         - teacher overrides with their own grade (Approved)
- POST  /{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade/approve - approve the AI draft; runs mastery/CLO/points/notification side effects
- POST  /{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade/reject  - discard the AI draft (back to Ungraded)
"""
import json
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404
from app.database.connection import get_db
from app.database.models import GeneratedContent, AssignmentSubmission, User, Rubric, CLOAttainment, CLOAttainmentEvidence
from app.assignments.schemas import SubmissionResponse, ManualGradeUpdate, GradeApproveRequest
from app.auth.routes import get_current_teacher
from app.notifications.service import create_notification
from app.notifications.types import NotificationType
from app.assignments import grading_service, viva_service
from app.knowledge_graph.services import build_node_id
from app.mastery import service as mastery_service
from app.gamification import service as gamification_service
from app.outcomes import services as outcomes_service
from app.assignments.routes._common import (
    GRADING_LOCK_TIMEOUT_SECONDS, _get_owned_assignment, _get_submission_or_404, _reset_grade_fields,
    _catalog_concepts, _retrieve_course_material,
)
from app.assignments.routes._serializers import _submission_to_response

router = APIRouter()


def _breakdown_with_clo_ids(result: dict, clo_by_id: dict) -> list[dict]:
    """The AI result's per-criterion scores, each tagged with the CLO its rubric
    criterion maps to (None when the criterion has no CLO)."""
    return [
        {**cs, "clo_id": (clo_by_id.get(cs.get("criterion_id")).clo_id if clo_by_id.get(cs.get("criterion_id")) else None)}
        for cs in result.get("criterion_scores", [])
    ]


def _acquire_grading_lock(db: Session, submission_id: int) -> bool:
    """Atomic single-flight guard against two near-simultaneous "Grade"/"Re-grade"
    requests running the AI call (and its DB writes) concurrently for the same
    submission - a plain "check then write" in Python has a race window between
    the check and the write; a conditional UPDATE does not, since the database
    itself only lets one of two concurrent UPDATEs win the row. A lock older than
    GRADING_LOCK_TIMEOUT_SECONDS is treated as abandoned (e.g. the process
    crashed mid-grade) rather than wedging the submission un-gradeable forever.
    Returns True if the lock was acquired (caller must clear it in a finally)."""
    now = datetime.utcnow()
    stale_cutoff = now - timedelta(seconds=GRADING_LOCK_TIMEOUT_SECONDS)
    acquired = (
        db.query(AssignmentSubmission)
        .filter(
            AssignmentSubmission.id == submission_id,
            or_(AssignmentSubmission.grading_locked_at.is_(None), AssignmentSubmission.grading_locked_at < stale_cutoff),
        )
        .update({"grading_locked_at": now}, synchronize_session=False)
    )
    db.commit()
    return acquired > 0


def _release_grading_lock(db: Session, submission_id: int) -> None:
    """Clear the grading lock so the submission can be graded again."""
    db.query(AssignmentSubmission).filter(AssignmentSubmission.id == submission_id).update(
        {"grading_locked_at": None}, synchronize_session=False
    )
    db.commit()



def _assignment_tasks(db: Session, assignment) -> list:
    """The numbered tasks of the AI-drafted handout this assignment was made from (empty for hand-made assignments)."""
    if not assignment.source_content_id:
        return []
    item = db.query(GeneratedContent).filter(GeneratedContent.id == assignment.source_content_id).first()
    try:
        return [t for t in (json.loads(item.payload_json or "{}").get("tasks") or []) if isinstance(t, dict)] if item else []
    except ValueError:
        return []


# UI→API: Assignments.tsx · "SubmissionId" button (handleGrade) → assignmentService.gradeSubmission
@router.post(
    "/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade",
    response_model=SubmissionResponse,
)
def grade_submission(
    course_id: int,
    assignment_id: int,
    submission_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Runs AI concept-level grading on one submission: extracts its text, compares
    it against the course's knowledge-graph concepts, and drafts a grade + explainable
    per-concept feedback. The result lands in "PendingReview", not visible to the
    student and with no downstream side effects (ConceptMastery, CLO attainment,
    gamification points, notification) yet - those all run only once a teacher
    actually approves it (see approve_grade below), so a bad or malicious AI grade
    a teacher rejects never leaves a trace in the student's own records. Safe to
    call again on an already-graded submission (e.g. after a resubmission) - it
    simply overwrites the previous pending result."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    submission = _get_submission_or_404(assignment, submission_id)

    if not _acquire_grading_lock(db, submission_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This submission is already being graded - try again shortly.",
        )

    try:
        try:
            # Typed answers are used as-is; uploaded files are downloaded and extracted.
            submission_text = grading_service.get_submission_text(submission)
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Could not extract text from this submission ({submission.file_filename or 'typed answer'}): {str(e)}",
            )

        concepts = _catalog_concepts(course)

        # Retrieve what this course actually taught about the assignment topic, so grading
        # judges the student against their own course rather than the model's general
        # knowledge of the subject. Best-effort - a course with no uploaded material still
        # grades against the brief, exactly as before.
        course_material = _retrieve_course_material(
            db, course.id, assignment, f"while grading submission {submission.id}, grading ungrounded")

        # A "Published" rubric is what grading actually uses - a still-Draft one (not
        # yet reviewed by the teacher) is deliberately ignored here, same review-gate
        # as every other AI output in this app.
        rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id, Rubric.status == "Published").first()
        rubric_criteria_for_prompt = (
            [
                {
                    "id": c.id, "title": c.title, "description": c.description, "max_points": c.max_points,
                    "levels": [{"id": lv.id, "label": lv.label, "points": lv.points, "description": lv.description} for lv in c.levels],
                }
                for c in rubric.criteria
            ]
            if rubric else None
        )

        try:
            result = grading_service.grade_submission_text(
                assignment.title, assignment.description, submission_text, concepts,
                course_material=course_material, rubric_criteria=rubric_criteria_for_prompt,
                **({"tasks": _assignment_tasks(db, assignment)} if _assignment_tasks(db, assignment) else {}),
            )
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        except RuntimeError as e:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))

        breakdown = None
        if rubric:
            clo_by_id = {c.id: c for c in rubric.criteria if c.clo_id}
            breakdown = _breakdown_with_clo_ids(result, clo_by_id)

        submission.grade = result["overall_grade"]
        submission.feedback = grading_service.format_feedback_text(result)
        submission.rubric_scores_json = json.dumps(breakdown) if breakdown is not None else None
        submission.pending_result_json = json.dumps(result)
        submission.grade_status = "PendingReview"
        db.commit()
        db.refresh(submission)
    finally:
        _release_grading_lock(db, submission_id)

    return _submission_to_response(submission)


# UI→API: Assignments.tsx · "Save" button (saveGradeOverride) → assignmentService.overrideGrade
@router.patch(
    "/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade",
    response_model=SubmissionResponse,
)
def override_grade(
    course_id: int,
    assignment_id: int,
    submission_id: int,
    payload: ManualGradeUpdate,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher review/approval step: replace or correct the AI-suggested grade and
    feedback with the teacher's own final call, per the proposal's requirement that
    teachers can "review, edit, and approve all AI-generated outputs". Does not
    touch ConceptMastery - that per-concept signal stays whatever the AI grading
    pass computed, since a teacher overriding the single overall number/feedback
    isn't necessarily correcting each concept's score. An explicit human decision
    like this clears any pending AI draft and is immediately Approved - no further
    gate, same end state as approve_grade below."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    submission = _get_submission_or_404(assignment, submission_id)

    submission.grade = max(0.0, min(100.0, payload.grade))
    viva_service.reset_written_grade(submission)
    submission.feedback = payload.feedback
    submission.grade_status = "Approved"
    submission.pending_result_json = None
    db.commit()
    db.refresh(submission)

    try:
        create_notification(
            db, submission.student_id, NotificationType.ASSIGNMENT_GRADED,
            title=f"'{assignment.title}' grade updated",
            message=f"Your teacher updated your grade to {round(submission.grade)}/100 in {course.name}.",
            link=f"/course/{course_id}",
        )
    except Exception as e:
        print(f"Warning: failed to notify student of grade override: {str(e)}")

    return _submission_to_response(submission)


# UI→API: Assignments.tsx · handleApprove() → assignmentService.approveGrade
@router.post(
    "/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade/approve",
    response_model=SubmissionResponse,
)
def approve_grade(
    course_id: int,
    assignment_id: int,
    submission_id: int,
    payload: Optional[GradeApproveRequest] = None,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher review step: turns a PendingReview AI grade into the student's real,
    visible grade - the gate every AI output in this app goes through before a
    student sees it. Only now do the grade's downstream side effects actually run
    (CLO attainment/PLO rollup, ConceptMastery, gamification points, notification) -
    running them at grade_submission time would have let a since-rejected AI draft
    permanently pollute a student's mastery/attainment history."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    submission = _get_submission_or_404(assignment, submission_id)

    if submission.grade_status != "PendingReview" or not submission.pending_result_json:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This submission has no pending AI grade to approve.",
        )

    result = json.loads(submission.pending_result_json)
    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id, Rubric.status == "Published").first()

    # Level overrides are resolved against the rubric's own RubricLevel rows, never
    # against the AI's echoed copy of them in pending_result_json - same "the level
    # IS the score, from the rubric itself" rule grading_service.py already applies.
    if payload and payload.criterion_levels and rubric:
        levels_by_criterion = {c.id: {lv.id: lv for lv in c.levels} for c in rubric.criteria}
        overrides = {
            o["criterion_id"]: o["level_id"] for o in payload.criterion_levels
            if isinstance(o, dict) and "criterion_id" in o and "level_id" in o
        }
        for cs in result.get("criterion_scores", []):
            chosen_level = levels_by_criterion.get(cs.get("criterion_id"), {}).get(overrides.get(cs.get("criterion_id")))
            if chosen_level is None:
                continue
            cs["points_earned"] = chosen_level.points
            cs["level_id"] = chosen_level.id
            cs["level_label"] = chosen_level.label

    clo_by_id = {c.id: c for c in rubric.criteria if c.clo_id} if rubric else {}
    if rubric:
        total_possible = sum(c.max_points for c in rubric.criteria) or 1.0
        total_earned = sum(cs.get("points_earned", 0) for cs in result.get("criterion_scores", []))
        result["overall_grade"] = max(0.0, min(100.0, (total_earned / total_possible) * 100))

    if payload and payload.overall_feedback is not None:
        result["overall_feedback"] = payload.overall_feedback

    breakdown = _breakdown_with_clo_ids(result, clo_by_id) if rubric else None

    submission.grade = result["overall_grade"]
    viva_service.reset_written_grade(submission)
    submission.feedback = grading_service.format_feedback_text(result)
    submission.rubric_scores_json = json.dumps(breakdown) if breakdown is not None else None
    submission.misconceptions_json = json.dumps(result.get("misconceptions") or [])
    submission.grade_status = "Approved"
    submission.pending_result_json = None

    touched_clo_ids: set = set()
    for cs in (breakdown or []):
        crit_clo = clo_by_id.get(cs.get("criterion_id"))
        if not crit_clo:
            continue
        touched_clo_ids.add(crit_clo.clo_id)
        pct = (cs["points_earned"] / cs["max_points"] * 100) if cs.get("max_points") else 0.0
        db.add(CLOAttainmentEvidence(
            student_id=submission.student_id, course_id=course_id, clo_id=crit_clo.clo_id,
            source_type="assignment", source_id=submission.id, score=pct,
        ))
        attainment = db.query(CLOAttainment).filter(
            CLOAttainment.student_id == submission.student_id,
            CLOAttainment.course_id == course_id,
            CLOAttainment.clo_id == crit_clo.clo_id,
        ).first()
        if attainment is None:
            db.add(CLOAttainment(
                student_id=submission.student_id, course_id=course_id, clo_id=crit_clo.clo_id,
                attainment_score=pct, evidence_count=1,
            ))
            # Flush now: several criteria can map to the same CLO, and without this
            # the next iteration's query can't see the pending row and inserts a
            # duplicate (UniqueViolation on uq_student_course_clo_attainment -> 500).
            db.flush()
        else:
            attainment.attainment_score = (
                (attainment.attainment_score * attainment.evidence_count) + pct
            ) / (attainment.evidence_count + 1)
            attainment.evidence_count += 1

    if course.catalog_id:
        for c in result.get("concept_scores", []):
            node_id = build_node_id(course.catalog_id, c.get("concept_name", ""))
            mastery_service.record_evidence(
                db, submission.student_id, course_id, course.catalog_id,
                node_id, c.get("concept_name", ""), float(c.get("score", 0)),
                source_type="assignment", source_id=submission.id,
            )

    gamification_service.award_points(
        db, submission.student_id, course_id, round(submission.grade / 10),
        reason=f"Graded: {assignment.title}", source_type="assignment", source_id=submission.id,
    )

    if touched_clo_ids:
        db.flush()
        for clo_id in touched_clo_ids:
            outcomes_service.recompute_plo_attainment(db, submission.student_id, clo_id)

    db.commit()
    db.refresh(submission)

    try:
        create_notification(
            db, submission.student_id, NotificationType.ASSIGNMENT_GRADED,
            title=f"'{assignment.title}' has been graded",
            message=f"You scored {round(submission.grade)}/100 in {course.name}. Open the assignment to see concept-level feedback.",
            link=f"/course/{course_id}",
        )
    except Exception as e:
        print(f"Warning: failed to notify student of grading: {str(e)}")

    return _submission_to_response(submission)


# UI→API: Assignments.tsx · "Reject" button (handleReject) → assignmentService.rejectGrade
@router.post(
    "/{course_id}/assignments/{assignment_id}/submissions/{submission_id}/grade/reject",
    response_model=SubmissionResponse,
)
def reject_grade(
    course_id: int,
    assignment_id: int,
    submission_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Discards a PendingReview AI grade entirely - the teacher considers it
    unusable and would rather grade manually (see override_grade) or re-run AI
    grading from scratch (see grade_submission). Nothing from a rejected draft
    was ever visible to the student (see _student_facing_submission), so this
    simply resets the submission back to Ungraded."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    submission = _get_submission_or_404(assignment, submission_id)

    if submission.grade_status != "PendingReview":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This submission has no pending AI grade to reject.",
        )

    _reset_grade_fields(submission)
    submission.grade_status = "Ungraded"
    db.commit()
    db.refresh(submission)

    return _submission_to_response(submission)


# UI→API: Assignments.tsx · "Approve all AI grades" button → assignmentService.approveAllGrades
@router.post("/{course_id}/assignments/{assignment_id}/grades/approve-all", response_model=List[SubmissionResponse])
def approve_all_grades(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Approves every pending AI grade of this assignment as it stands (no overrides) in one go, each exactly as the
    single approve does (attainment, mastery, notification). For the teacher who has skimmed the drafts and agrees."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    pending = [s.id for s in assignment.submissions if s.grade_status == "PendingReview" and s.pending_result_json]
    for sid in pending:
        try:
            approve_grade(course_id, assignment_id, sid, None, db, current_teacher)
        except HTTPException:
            db.rollback()
    db.refresh(assignment)
    return [_submission_to_response(s) for s in assignment.submissions]
