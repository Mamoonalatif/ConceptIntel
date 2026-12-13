"""Concept graph read endpoints (mounted under /graph):
  GET /graph/course/{course_id}  - the shared concept graph (teachers/admin/coordinators only)
  GET /graph/stats/{course_id}   - node/edge/difficulty counts for the graph
  GET /graph/search/{course_id}  - search concept nodes by name or description
"""
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import User
from app.knowledge_graph.schemas import GraphResponse
from app.knowledge_graph.services import neo4j_service
from app.auth.routes import get_current_user
from app.knowledge_graph.routes._common import _resolve_catalog_id, _get_accessible_course

router = APIRouter()


# UI→API: Assignments.tsx · "Edit" button (startEdit) → graphService.getGraph
# UI→API: Assignments.tsx · openComposer() → graphService.getGraph
# UI→API: KnowledgeGraph.tsx · loadGraphData() → graphService.getGraph
@router.get("/course/{course_id}", response_model=GraphResponse)
def get_graph_by_course(
    course_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Retrieve the shared concept graph for the catalog course behind this section.
    Students don't view/interact with the raw graph directly (they work with it
    indirectly, via generated study materials, mastery tracking, and the Adaptive
    Engine's revision plan) - teachers/admin/coordinators can always see it, since
    they need to review/build it before approval."""
    course = _get_accessible_course(db, course_id, current_user)

    if current_user.role.lower() == "student":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Students don't have direct access to the concept graph.",
        )

    # Return graph representation from Neo4j, keyed by the shared catalog_id
    try:
        return neo4j_service.get_catalog_graph(_resolve_catalog_id(course), strict=True)
    except ConnectionError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The knowledge graph database (Neo4j) is unreachable right now. Please retry in a moment.",
        )


@router.get("/relations/{course_id}")
def get_graph_relations(
    course_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Typed relations between the course's concepts (PART_OF, EXAMPLE_OF, CONTRASTS_WITH, RELATED_TO), for the
    graph's detailed view. The prerequisite graph itself comes from GET /graph/course/{course_id}."""
    course = _get_accessible_course(db, course_id, current_user)
    if current_user.role.lower() == "student":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Students don't have direct access to the concept graph.")
    try:
        return {"relations": neo4j_service.get_concept_relations(_resolve_catalog_id(course), strict=True)}
    except ConnectionError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The knowledge graph database (Neo4j) is unreachable right now. Please retry in a moment.",
        )


@router.get("/stats/{course_id}")
def get_graph_stats(
    course_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Return analytics stats for a course's shared concept graph."""
    course = _get_accessible_course(db, course_id, current_user)
    return neo4j_service.get_graph_stats(_resolve_catalog_id(course))


@router.get("/search/{course_id}")
def search_course_concepts(
    course_id: int,
    q: str = Query(..., min_length=1, description="Search query string"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Search concept nodes for a course by name or description."""
    course = _get_accessible_course(db, course_id, current_user)
    results = neo4j_service.search_concepts(_resolve_catalog_id(course), q)
    return {"results": results, "count": len(results)}
