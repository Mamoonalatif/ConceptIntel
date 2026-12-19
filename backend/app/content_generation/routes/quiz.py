"""Student quiz taking (mounted under /courses).

Endpoints:
  POST /courses/{course_id}/content/{content_id}/attempt - submit answers to an approved quiz/MCQ set; graded mechanically, feeds mastery + gamification
"""
import json

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404
from app.database.connection import get_db
from app.database.models import GeneratedContent, QuizAttempt, User
from app.content_generation.schemas import QuizSubmitRequest, QuizResultOut
from app.auth.routes import get_current_student
from app.courses.access import assert_course_access
from app.mastery import service as mastery_service
from app.gamification import service as gamification_service

router = APIRouter()


# UI→API: ContentViewers.tsx · "Submit answers" button (handleSubmit) → contentGenerationService.submitAttempt
@router.post("/{course_id}/content/{content_id}/attempt", response_model=QuizResultOut)
def submit_quiz_attempt(
    course_id: int,
    content_id: int,
    payload: QuizSubmitRequest,
    db: Session = Depends(get_db),
    current_student: User = Depends(get_current_student),
):
    """Mechanical (no AI call) grading of an MCQ/quiz attempt - the answer key is
    already stored in the item's payload. Score feeds ConceptMastery exactly like
    Assignment Evaluation does, so quiz completion also counts as observation
    evidence for the Adaptive Engine and Gamification."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_student)

    item = db.query(GeneratedContent).filter(
        GeneratedContent.id == content_id, GeneratedContent.course_id == course_id
    ).first()
    if not item or not (item.status == "Approved" or (item.status == "Private" and item.created_by_teacher_id == current_student.id)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz not found or not yet approved.")
    if item.content_type not in ("mcq", "quiz"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This content item isn't a quiz.")

    questions = json.loads(item.payload_json)["questions"]
    if len(payload.answers) != len(questions):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Expected {len(questions)} answers, got {len(payload.answers)}.")

    per_question = []
    correct_count = 0
    for q, selected in zip(questions, payload.answers):
        is_correct = selected == q["correct_index"]
        if is_correct:
            correct_count += 1
        per_question.append({
            "question": q["question"], "your_answer": selected,
            "correct_index": q["correct_index"], "correct": is_correct, "explanation": q["explanation"],
        })

    score = round((correct_count / len(questions)) * 100, 1) if questions else 0.0

    db.add(QuizAttempt(
        content_id=content_id, student_id=current_student.id, course_id=course_id,
        answers_json=json.dumps(payload.answers), score=score,
    ))

    mastery_service.record_evidence(
        db, current_student.id, course_id, item.catalog_id,
        item.concept_node_id, item.concept_name, score,
        source_type="quiz", source_id=item.id,
    )
    gamification_service.award_points(
        db, current_student.id, course_id, round(score / 10),
        reason=f"Completed quiz: {item.title}", source_type="quiz", source_id=item.id,
    )

    db.commit()

    return QuizResultOut(score=score, correct_count=correct_count, total_count=len(questions), per_question=per_question)
