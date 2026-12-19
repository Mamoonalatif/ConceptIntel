"""Neo4jService mixin: whole-catalog graph reads (nodes+edges for the graph view, and the
count/difficulty stats)."""
import time
from typing import List, Dict, Any

from app.knowledge_graph.graph_store.connection import GRAPH_CACHE

# Seconds a cached graph may be served. Writes clear it at once; this only bounds staleness if another
# process (a second worker) edited the graph.
GRAPH_CACHE_TTL = 60.0


class CatalogGraphReadMixin:
    """Catalog-wide graph reads. Relies on `self.query` / `self._ensure_connected` /
    `self.driver` from Neo4jConnectionMixin."""

    def get_catalog_graph(self, catalog_id: int, strict: bool = False) -> Dict[str, List[Dict[str, Any]]]:
        """Fetch all concept nodes and their relationships shared by a catalog course.

        Never fabricates data: when Neo4j is unreachable this used to return a
        hard-coded "Fundamentals of Programming -> ... -> Sorting" placeholder graph
        for EVERY course, so e.g. Calculus showed unrelated programming concepts with
        made-up links (and rubrics/content were generated from them). It now returns
        an empty graph, or raises ConnectionError when strict=True so the graph
        endpoint can report a real 503 instead of a wrong picture."""
        self._ensure_connected()
        if not self.driver:
            if strict:
                raise ConnectionError("Neo4j database connection is not available.")
            return {"nodes": [], "edges": []}

        node_query = """
        MATCH (c:Concept {catalog_id: $catalog_id})
        RETURN c.id AS id, c.name AS name, c.description AS description,
               c.difficulty AS difficulty, c.catalog_id AS catalog_id,
               c.importance_score AS importance_score,
               c.learning_outcomes AS learning_outcomes,
               c.material AS material,
               c.depth AS depth
        """
        hit = GRAPH_CACHE.get(catalog_id)
        if hit and time.monotonic() - hit[0] < GRAPH_CACHE_TTL:
            # Copies, so a caller that edits the nodes it was handed can't corrupt later requests.
            return {"nodes": [dict(n) for n in hit[1]["nodes"]], "edges": [dict(e) for e in hit[1]["edges"]]}
        from app.core.cache import cache
        shared = cache.get_json(f"graph:{catalog_id}") if cache.page_cache and not strict else None
        if shared and shared.get("nodes"):
            GRAPH_CACHE[catalog_id] = (time.monotonic(), shared)
            return {"nodes": [dict(n) for n in shared["nodes"]], "edges": [dict(e) for e in shared["edges"]]}
        nodes_res = self.query(node_query, {"catalog_id": catalog_id}, raise_on_error=strict)

        rel_query = """
        MATCH (src:Concept {catalog_id: $catalog_id})-[r:PREREQUISITE]->(tgt:Concept {catalog_id: $catalog_id})
        RETURN src.id AS source, tgt.id AS target, r.reason AS reason, r.confidence AS confidence,
               r.source AS source_ref, r.needs_review AS needs_review
        """
        edges_res = self.query(rel_query, {"catalog_id": catalog_id}, raise_on_error=strict)

        graph = {
            "nodes": nodes_res,
            "edges": [{"id": f"{e['source']}->{e['target']}", "source": e["source"], "target": e["target"],
                       "reason": e.get("reason") or "", "confidence": e.get("confidence"),
                       "source_ref": e.get("source_ref") or "", "needs_review": bool(e.get("needs_review"))}
                      for e in edges_res]
        }
        if nodes_res:  # never cache an empty result: it may just mean Neo4j was briefly unreachable
            GRAPH_CACHE[catalog_id] = (time.monotonic(), {"nodes": [dict(n) for n in nodes_res], "edges": [dict(e) for e in graph["edges"]]})
            if cache.page_cache:
                cache.set_json(f"graph:{catalog_id}", {"nodes": nodes_res, "edges": graph["edges"]}, ttl_seconds=int(GRAPH_CACHE_TTL))
        return graph

    def get_graph_stats(self, catalog_id: int) -> Dict[str, Any]:
        """Return analytics stats for a catalog course's shared graph."""
        self._ensure_connected()
        if not self.driver:
            return {"node_count": 0, "edge_count": 0, "easy_count": 0, "medium_count": 0, "hard_count": 0}

        node_query = """
        MATCH (c:Concept {catalog_id: $catalog_id})
        RETURN count(c) AS total,
               sum(CASE WHEN toLower(c.difficulty) = 'easy'   THEN 1 ELSE 0 END) AS easy_count,
               sum(CASE WHEN toLower(c.difficulty) = 'medium' THEN 1 ELSE 0 END) AS medium_count,
               sum(CASE WHEN toLower(c.difficulty) = 'hard'   THEN 1 ELSE 0 END) AS hard_count
        """
        edge_query = """
        MATCH (src:Concept {catalog_id: $catalog_id})-[r:PREREQUISITE]->(tgt:Concept {catalog_id: $catalog_id})
        RETURN count(r) AS total_edges
        """
        node_stats = self.query(node_query, {"catalog_id": catalog_id})
        edge_stats  = self.query(edge_query,  {"catalog_id": catalog_id})

        stats = node_stats[0] if node_stats else {}
        edges = edge_stats[0] if edge_stats else {}

        return {
            "node_count":   stats.get("total", 0),
            "edge_count":   edges.get("total_edges", 0),
            "easy_count":   stats.get("easy_count", 0),
            "medium_count": stats.get("medium_count", 0),
            "hard_count":   stats.get("hard_count", 0),
        }
