"""Neo4j graph service: stores and queries the concept graph (Concept nodes joined by PREREQUISITE edges).
Everything is keyed by catalog_id so all sections of one catalog course share a single graph.

`Neo4jService` is assembled from the mixins in app/knowledge_graph/graph_store/ (connection, node
operations, prerequisite edges, chapter hierarchy, catalog reads); `neo4j_service` is the shared
singleton. Names other modules import (build_node_id, _find_existing_match, ...) are re-exported here."""
from app.knowledge_graph.graph_store.connection import (  # noqa: F401  (re-exported)
    Neo4jConnectionMixin, NEO4J_RECONNECT_COOLDOWN_SECONDS, logger,
)
from app.knowledge_graph.graph_store.helpers import build_node_id, _normalize, _find_existing_match  # noqa: F401
from app.knowledge_graph.graph_store.node_ops import ConceptNodeMixin
from app.knowledge_graph.graph_store.edge_ops import PrerequisiteEdgeMixin
from app.knowledge_graph.graph_store.hierarchy_ops import ChapterHierarchyMixin
from app.knowledge_graph.graph_store.catalog_reads import CatalogGraphReadMixin


# Wrapper around the Neo4j driver with lazy connection, automatic reconnect and graceful empty results.
class Neo4jService(
    Neo4jConnectionMixin,
    ConceptNodeMixin,
    PrerequisiteEdgeMixin,
    ChapterHierarchyMixin,
    CatalogGraphReadMixin,
):
    """
    All Concept nodes/relationships are keyed by `catalog_id` (CourseCatalog.id), not
    by an individual Course section's id - this is what makes the graph shared across
    every teacher/section teaching the same catalog course, per the scope doc's
    "shared concept graph" requirement. Callers (routes.py) are responsible for
    resolving a Course.id to its catalog_id before calling into this service.
    """


# Shared singleton used by every route/service; it connects lazily on first use.
# Initialize global Neo4j service instance
neo4j_service = Neo4jService()
