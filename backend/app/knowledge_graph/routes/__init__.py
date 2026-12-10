"""Concept-graph API routes (mounted at /graph): view the graph, approve/reject it, and propose edits.
Every change is only a *proposal* stored in the DB; a course coordinator must approve it before it is
written to Neo4j (see app/knowledge_graph/revision_service/).

The single `router` (prefix /graph, tag "Concept Graph") is assembled from one sub-router per feature:
graph_view, course_approval, node_edits, node_material, revisions, edit_proposals."""
from fastapi import APIRouter

from app.knowledge_graph.routes._common import _resolve_catalog_id, _get_owned_course  # noqa: F401  (re-exported)
from app.knowledge_graph.routes import (
    graph_view, course_approval, node_edits, node_material, revisions, edit_proposals,
)

router = APIRouter(prefix="/graph", tags=["Concept Graph"])
router.include_router(graph_view.router)
router.include_router(course_approval.router)
router.include_router(node_edits.router)
router.include_router(node_material.router)
router.include_router(revisions.router)
router.include_router(edit_proposals.router)
