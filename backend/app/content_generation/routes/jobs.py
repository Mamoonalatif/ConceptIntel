"""Background generation job status (mounted under /courses).

Endpoints:
  GET /courses/{course_id}/content/jobs          - this teacher's recent generation jobs for the course
  GET /courses/{course_id}/content/jobs/{job_id} - one job's status (polled by the progress modal)
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404
from app.database.connection import get_db
from app.database.models import ContentGenerationJob, User
from app.content_generation.schemas import GenerationJobOut
from app.auth.routes import get_current_teacher

router = APIRouter()


@router.get("/{course_id}/content/jobs", response_model=list[GenerationJobOut])
def list_generation_jobs(
    course_id: int,
    active_only: bool = False,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """This teacher's recent generation jobs for the course.

    Scoped to the caller, not the course: a job is a personal piece of work in
    progress, and one teacher does not need to watch another's queue.
    """
    _get_course_or_404(db, course_id)
    q = db.query(ContentGenerationJob).filter(
        ContentGenerationJob.course_id == course_id,
        ContentGenerationJob.teacher_id == current_teacher.id,
    )
    if active_only:
        q = q.filter(ContentGenerationJob.status.in_(("Queued", "Running")))
    rows = q.order_by(ContentGenerationJob.created_at.desc()).limit(max(1, min(limit, 100))).all()
    return [GenerationJobOut.model_validate(r) for r in rows]


# UI→API: GenerationProgressModal.tsx · (module level)() → contentGenerationService.getJob
@router.get("/{course_id}/content/jobs/{job_id}", response_model=GenerationJobOut)
def get_generation_job(
    course_id: int,
    job_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Polled by the progress modal until the job leaves Queued/Running."""
    job = db.query(ContentGenerationJob).filter(
        ContentGenerationJob.id == job_id,
        ContentGenerationJob.course_id == course_id,
        ContentGenerationJob.teacher_id == current_teacher.id,
    ).first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Generation job not found")
    return GenerationJobOut.model_validate(job)
