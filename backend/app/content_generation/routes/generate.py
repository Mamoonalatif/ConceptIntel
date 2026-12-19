"""Generate learning material for a concept (mounted under /courses).

Endpoints:
  POST /courses/{course_id}/content/generate        - generate one item synchronously (201)
  POST /courses/{course_id}/content/generate-async  - queue a background generation job (202)
"""
import json
from app.rubric_templates import service as rubric_service

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404
from app.core import quota
from app.database.connection import get_db
from app.database.models import ContentGenerationJob, GeneratedContent, CLO, User
from app.content_generation.schemas import GenerateContentRequest, GeneratedContentOut, GenerationJobOut
from app.content_generation import service as generation_service
from app.content_generation.jobs import run_generation_job
from app.content_generation.routes.common import _to_out, _resolve_target_concept, ensure_groundable, depth_note
from app.auth.routes import get_current_teacher, get_current_student
from app.courses.access import assert_course_access
from app.rag.retrieval import (
    retrieve_for_concept, retrieve_or_raise, format_excerpts, GroundingError, USE_MATERIAL_REQUIRED_MESSAGE,
)
from app.content_processing.pipeline_service import get_course_outline_text

router = APIRouter()


@router.post("/{course_id}/content/generate", response_model=GeneratedContentOut, status_code=status.HTTP_201_CREATED)
def generate_content(
    course_id: int,
    payload: GenerateContentRequest,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Generates one learning-material item (flashcards/MCQs/quiz/study guide) for
    a single knowledge-graph concept and stores it as PendingReview - nothing is
    visible to students until a teacher approves it (see the /review endpoint)."""
    course = _get_course_or_404(db, course_id)
    if course.teacher_id != current_teacher.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not the instructor of this course.")
    if not course.catalog_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This course has no catalog entry / concept graph yet.")
    if payload.extra_concept_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Several concepts in one item are generated through generate-async.")
    if payload.extra_clo_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Several outcomes in one assignment are generated through generate-async.")
    target = _resolve_target_concept(course.catalog_id, payload)
    ensure_groundable(db, course_id, payload, target)  # refuse BEFORE spending quota
    quota.check_and_increment(db, current_teacher.id)
    db.commit()  # counted the instant it clears the cap, regardless of what happens below

    node_id = target["node_id"]
    concept_name = target["name"]
    description = target["description"]
    parent_name = target["parent_name"]

    # Ground the generation in the course's own uploaded material. Deliberately
    # best-effort: a course with nothing uploaded yet, or an embedding backend that is
    # briefly unavailable, should still be able to generate from the concept
    # description rather than failing the request outright.
    # A document supplied with this request wins outright: the teacher picked it for
    # THIS generation, so retrieving the course's own material as well would only
    # dilute it. Same rule as the async path in jobs.py.
    source_text = (payload.source_text or "").strip()
    excerpts = ""
    excerpt_count = 0
    if not source_text:
        # Always grounded: with no supplied document there MUST be course material to draw on.
        if not payload.use_course_material:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=USE_MATERIAL_REQUIRED_MESSAGE)
        try:
            hits = retrieve_or_raise(db, course_id, concept_name, description)
        except GroundingError as e:
            raise HTTPException(status_code=e.status_code, detail=e.message)
        # Combined material teaches the prerequisite too, so it needs that
        # concept's excerpts as well - otherwise the foundation half is written
        # from the model's general knowledge while the rest is grounded. (Extra, so best-effort.)
        if target["combine"] and parent_name:
            try:
                seen = {h.get("chunk_id") for h in hits}
                for h in retrieve_for_concept(db, course_id, parent_name, target["parent_description"]):
                    if h.get("chunk_id") not in seen:
                        hits.append(h)
                        seen.add(h.get("chunk_id"))
            except Exception as e:
                print(f"Warning: prerequisite retrieval failed for '{parent_name}': {str(e)}")
        excerpts = format_excerpts(hits)
        excerpt_count = len(hits)

    # A combined set covers two concepts, so its title has to say so - otherwise a
    # teacher's library shows two identically-named sets that behave differently.
    subject = f"{parent_name} + {concept_name}" if target["combine"] and parent_name else concept_name
    # The course outline is scope, not source material. It never enters RAG (see
    # app/rag/pipeline.py) precisely because its chunks match every query; passed here
    # whole, the same document tells the model which aspects of the concept this course
    # actually reaches. Concept extraction already uses it the same way.
    course_outline = ""
    try:
        course_outline = get_course_outline_text(db, course_id)
    except Exception as e:
        print(f"Warning: could not load the course outline for course {course_id}: {str(e)}")

    # The single CLO the teacher explicitly picked for THIS item (the "Link to CLO"
    # dropdown) - fetched once here so flashcards/MCQ/study-guide generation can
    # actually target it, not just record it on the row after the fact.
    target_clo = None
    if payload.clo_id:
        clo_row = db.query(CLO).filter(CLO.id == payload.clo_id, CLO.catalog_id == course.catalog_id).first()
        if clo_row:
            target_clo = {"code": clo_row.code, "title": clo_row.title, "description": clo_row.description or ""}

    shared = dict(
        difficulty=payload.difficulty,
        rag_context=excerpts,
        parent_concept=parent_name,
        parent_description=target["parent_description"],
        combine_with_parent=target["combine"],
        course_outline=course_outline,
        language=payload.language,
        source_text=source_text,
    )

    # After retrieval (which used the plain description): tell the generator how deep the course goes.
    description = description + depth_note(target.get("depth"))
    try:
        if payload.content_type == "flashcard":
            result = generation_service.generate_flashcards(
                concept_name, description, payload.card_count, clo=target_clo, **shared
            )
            title = f"Flashcards: {subject}"
        elif payload.content_type in ("mcq", "quiz"):
            result = generation_service.generate_mcq(
                concept_name, description, payload.question_count,
                question_styles=payload.question_styles,
                import_existing=payload.import_existing and bool(source_text),
                clo=target_clo, **shared
            )
            title = f"{'Quiz' if payload.content_type == 'quiz' else 'Practice MCQs'}: {subject}"
        elif payload.content_type == "assignment":
            clos = [
                {"code": c.code, "title": c.title}
                for c in db.query(CLO).filter(CLO.catalog_id == course.catalog_id).order_by(CLO.code.asc()).all()
            ]
            result = generation_service.generate_assignment(
                concept_name, description, clos=clos, criteria_count=payload.criteria_count, **shared
            )
            title = f"Assignment: {subject}"
        elif payload.content_type == "slides":
            result = generation_service.generate_slides(
                concept_name, description, payload.slide_count, clo=target_clo, **shared
            )
            title = f"Slides: {subject}"
        else:  # study_guide
            result = generation_service.generate_study_guide(
                concept_name, description, clo=target_clo, **shared
            )
            title = f"Study Guide: {subject}"
        result = rubric_service.apply(
            db, current_teacher.id, payload.content_type, payload.rubric_template_id, result, concept_name,
            target_clo["code"] if target_clo else None,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))

    item = GeneratedContent(
        course_id=course_id, catalog_id=course.catalog_id,
        concept_node_id=node_id, concept_name=concept_name,
        content_type=payload.content_type, title=title, payload_json=json.dumps(result),
        difficulty=payload.difficulty,
        # A supplied document counts as one grounding source, otherwise the library
        # would badge a document-grounded set "Ungrounded".
        grounded_excerpts=excerpt_count or (1 if source_text else 0),
        language=payload.language,
        clo_id=payload.clo_id,
        created_by_teacher_id=current_teacher.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return _to_out(item, db)


# UI→API: ContentGeneration.tsx · "Generating" button (handleGenerate) → contentGenerationService.generateAsync
# UI→API: KnowledgeGraph.tsx · "Busy" button (handleGenerateFromGraph) → contentGenerationService.generateAsync
@router.post("/{course_id}/content/generate-async", response_model=GenerationJobOut, status_code=status.HTTP_202_ACCEPTED)
def generate_content_async(
    course_id: int,
    payload: GenerateContentRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Queues a generation job and returns immediately with its id.

    This is the path the UI uses. The synchronous /content/generate endpoint is kept
    for scripts and for the in-graph quick action, but a 30-90 second HTTP request is
    the wrong shape for the main flow: it makes the teacher watch a spinner, loses the
    work on a refresh, and can be killed by a gateway timeout AFTER the model has
    already been paid for.

    Validation that can fail fast (course ownership, concept exists, prerequisite
    present) happens HERE rather than in the job, so an impossible request is rejected
    while the teacher is still looking at the form instead of surfacing minutes later
    as a failed job.
    """
    course = _get_course_or_404(db, course_id)
    if course.teacher_id != current_teacher.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not the instructor of this course.")
    if not course.catalog_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This course has no catalog entry / concept graph yet.")
    # Raises 400/404 on an impossible request before anything is queued.
    target = _resolve_target_concept(course.catalog_id, payload)
    ensure_groundable(db, course_id, payload, target)  # refuse now, before spending quota or queueing
    quota.check_and_increment(db, current_teacher.id)
    db.commit()

    job = ContentGenerationJob(
        course_id=course_id,
        teacher_id=current_teacher.id,
        status="Queued",
        stage="Queued",
        concept_node_id=target["node_id"],
        concept_name=target["name"],
        content_type=payload.content_type,
        difficulty=payload.difficulty,
        request_json=json.dumps(payload.model_dump()),
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    background_tasks.add_task(run_generation_job, job.id)
    return GenerationJobOut.model_validate(job)


MY_PRACTICE_TYPES = ("flashcard", "mcq", "quiz")
MY_PRACTICE_MAX_ACTIVE = 2


# UI→API: StudyModes.tsx · "Make my own" panel → contentGenerationService.generateMyPractice
@router.post("/{course_id}/content/my-practice", response_model=GenerationJobOut, status_code=status.HTTP_202_ACCEPTED)
def generate_my_practice(
    course_id: int,
    payload: GenerateContentRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_student: User = Depends(get_current_student),
):
    """A student's own flashcards / practice questions / test on any concept of the course. One AI call, only when they click.
    The set is saved as "Private": only its owner can see or drill it, and a teacher's review queue never holds it."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_student)
    if not course.catalog_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This course has no concept graph yet.")
    if payload.content_type not in MY_PRACTICE_TYPES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You can make flashcards, practice questions or a test.")
    # Students get a plain, course-grounded set: no pasted documents, no multi-concept merges, a modest size.
    payload.source_text = ""
    payload.extra_concept_ids = []
    payload.extra_clo_ids = []
    payload.clo_id = None
    payload.target = "concept"
    payload.use_course_material = True
    payload.card_count = max(3, min(payload.card_count, 20))
    payload.question_count = max(3, min(payload.question_count, 15))
    active = db.query(ContentGenerationJob).filter(
        ContentGenerationJob.teacher_id == current_student.id,
        ContentGenerationJob.status.in_(("Queued", "Running")),
    ).count()
    if active >= MY_PRACTICE_MAX_ACTIVE:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Two of your sets are still being written. Wait for them to finish.")
    target = _resolve_target_concept(course.catalog_id, payload)
    ensure_groundable(db, course_id, payload, target)
    quota.check_and_increment(db, current_student.id)
    db.commit()
    job = ContentGenerationJob(
        course_id=course_id, teacher_id=current_student.id, status="Queued", stage="Queued",
        concept_node_id=target["node_id"], concept_name=target["name"],
        content_type=payload.content_type, difficulty=payload.difficulty,
        request_json=json.dumps(payload.model_dump()),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    background_tasks.add_task(run_generation_job, job.id)
    return GenerationJobOut.model_validate(job)


# UI→API: StudyModes.tsx · "Delete" on a student's own set → contentGenerationService.deleteMyPractice
@router.delete("/{course_id}/content/my-practice/{content_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_my_practice(
    course_id: int, content_id: int,
    db: Session = Depends(get_db), current_student: User = Depends(get_current_student),
):
    item = db.query(GeneratedContent).filter(
        GeneratedContent.id == content_id, GeneratedContent.course_id == course_id,
        GeneratedContent.status == "Private", GeneratedContent.created_by_teacher_id == current_student.id,
    ).first()
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Practice set not found.")
    db.delete(item)
    db.commit()
    return None
