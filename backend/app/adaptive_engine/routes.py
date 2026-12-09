# Adaptive Engine API: endpoints returning a personalised revision plan for a student
# (own plan for students, any student's plan for teachers/oversight roles).
import time
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import ConceptMastery, Course, Enrollment, User
from app.adaptive_engine.schemas import RevisionPlanOut
from app.adaptive_engine import service as adaptive_service
from app.auth.routes import get_current_user, get_current_student
from app.courses.access import assert_course_access, ACTIVE_ENROLLMENT_STATUSES
from app.adaptive_engine import insights
from app.knowledge_graph.services import neo4j_service

# All routes are mounted under /courses so they read as /courses/{id}/adaptive/...
router = APIRouter(prefix="/courses", tags=["Adaptive Engine"])


def _get_course_or_404(db: Session, course_id: int) -> Course:
    """Fetch the course by id or raise a 404 - shared guard for both endpoints."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    return course


@router.get("/{course_id}/adaptive/my-plan", response_model=RevisionPlanOut)
def get_my_revision_plan(
    course_id: int,
    db: Session = Depends(get_db),
    current_student: User = Depends(get_current_student),
):
    """The current student's personalized revision plan for this course - weak
    concepts, foundational ones prioritized, each linked to approved study
    materials if any exist. Empty plan means no weak concepts (or no graded
    evidence yet)."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_student)
    return adaptive_service.build_revision_plan(db, current_student.id, course_id, course)


@router.get("/{course_id}/adaptive/student/{student_id}", response_model=RevisionPlanOut)
def get_student_revision_plan(
    course_id: int,
    student_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Teacher/oversight view of one student's revision plan - the "what is this
    student struggling with, specifically" drill-down the Analytics Dashboard links
    into."""
    course = _get_course_or_404(db, course_id)
    if current_user.role.lower() == "student":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Use /adaptive/my-plan for your own plan.")
    assert_course_access(db, course, current_user)
    return adaptive_service.build_revision_plan(db, student_id, course_id, course)


_GRAPH_TTL = 600.0   # graph edits are rare; a read-only mastery map can be up to 10 min behind
_graph_cache: dict = {}
_refreshing: set = set()


def _fetch_graph(catalog_id: int) -> dict:
    graph = neo4j_service.get_catalog_graph(catalog_id, strict=True)
    if graph.get("nodes"):
        _graph_cache[catalog_id] = (time.time(), graph)
    return graph


def _refresh_in_background(catalog_id: int) -> None:
    import threading
    if catalog_id in _refreshing:
        return
    _refreshing.add(catalog_id)

    def run():
        try:
            _fetch_graph(catalog_id)
        except Exception:  # noqa: BLE001 - keep serving the stale copy
            pass
        finally:
            _refreshing.discard(catalog_id)
    threading.Thread(target=run, daemon=True).start()


def _graph_for(course: Course) -> dict:
    """Catalog graph, cached (stale-while-revalidate): the hosted Neo4j round trip alone can take
    10+ seconds, so once a copy exists it is served instantly and refreshed in the background."""
    if not course.catalog_id:
        return {"nodes": [], "edges": []}
    hit = _graph_cache.get(course.catalog_id)
    if hit:
        if time.time() - hit[0] >= _GRAPH_TTL:
            _refresh_in_background(course.catalog_id)
        return hit[1]
    try:
        # strict: an unreachable graph database must be an error, not an empty "all grey" map.
        return _fetch_graph(course.catalog_id)
    except Exception:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="The concept graph is temporarily unavailable. Please try again in a moment.")


@router.get("/{course_id}/adaptive/my-map")
def get_my_concept_map(
    course_id: int,
    db: Session = Depends(get_db),
    current_student: User = Depends(get_current_student),
):
    """The student's own read-only concept map: every concept in the course graph coloured by
    this student's mastery, plus prerequisite-gap diagnoses for their weak concepts. Returns only
    the student's own scores - it is NOT the editable teacher graph."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_student)
    graph = _graph_for(course)
    rows = db.query(ConceptMastery).filter(
        ConceptMastery.student_id == current_student.id, ConceptMastery.course_id == course_id).all()
    mastery = {r.concept_node_id: (float(r.mastery_score), int(r.evidence_count)) for r in rows}
    return insights.build_student_map(graph.get("nodes", []), graph.get("edges", []), mastery)


@router.get("/{course_id}/adaptive/heatmap")
def get_class_heatmap(
    course_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Teacher/oversight view: which concepts the class is weak on, weakest first."""
    course = _get_course_or_404(db, course_id)
    if current_user.role.lower() == "student":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Teachers only.")
    assert_course_access(db, course, current_user)
    graph = _graph_for(course)
    enrolled = db.query(Enrollment).filter(
        Enrollment.course_id == course_id, Enrollment.status.in_(ACTIVE_ENROLLMENT_STATUSES)).count()
    rows = db.query(ConceptMastery.concept_node_id, ConceptMastery.student_id,
                    ConceptMastery.mastery_score, ConceptMastery.evidence_count
                    ).filter(ConceptMastery.course_id == course_id).all()
    return {"course_id": course_id, "enrolled": enrolled,
            "concepts": insights.build_heatmap(graph.get("nodes", []), [tuple(r) for r in rows], enrolled)}
