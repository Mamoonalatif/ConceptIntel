"""Helpers shared by the concept-graph route modules: catalog-id resolution, the owned-course
alias, and the course/node lookups that several endpoints repeat."""
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.courses.access import get_owned_course_or_404 as _get_owned_course  # noqa: F401  (re-exported)
from app.courses.access import assert_course_access
from app.database.models import Course, User
from app.auth.routes import CourseScope
from app.knowledge_graph.services import neo4j_service


def _resolve_catalog_id(course: Course) -> int:
    """
    Concept nodes are keyed by catalog_id so the graph is shared across every
    section/teacher of the same catalog course. Courses created before catalog
    linkage existed (or created without picking a catalog entry) fall back to
    using their own Course.id as a standalone "catalog" - they just don't share
    a graph with anyone else, which matches their previous (pre-sharing) behavior.
    """
    return course.catalog_id if course.catalog_id is not None else course.id


def _get_accessible_course(db: Session, course_id: int, current_user: User) -> Course:
    """Loads a course (404 if missing) and checks the user may access it."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    assert_course_access(db, course, current_user)
    return course


def _get_coordinator_course(db: Session, course_id: int, scope: CourseScope) -> Course:
    """Loads a course (404 if missing) and checks the coordinator is assigned to its catalog
    subject (scope.catalog_ids is None only for an admin)."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    if scope.catalog_ids is not None and course.catalog_id not in scope.catalog_ids:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not assigned as this course's Course Coordinator."
        )
    return course


def _find_node_or_404(catalog_id: int, node_id: str) -> dict:
    """Returns the Concept node `node_id` from the catalog's graph, or raises the 404 every
    node-level proposal endpoint uses."""
    graph = neo4j_service.get_catalog_graph(catalog_id)
    target_node = next((n for n in graph["nodes"] if n["id"] == node_id), None)
    if not target_node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Concept node '{node_id}' not found in course graph."
        )
    return target_node
