"""Neo4jService mixin: Concept node writes (create / bulk create / update / delete), the
material setter, and node-level reads (existing names, text search)."""
from typing import List, Dict, Any, Optional

from app.knowledge_graph.graph_store.helpers import build_node_id


class ConceptNodeMixin:
    """Concept node operations. Relies on `self.query` / `self._ensure_connected` / `self.driver`
    from Neo4jConnectionMixin."""

    # Single-item writes (MERGE creates the node/edge if missing, otherwise updates it).
    def create_concept_node(self, catalog_id: int, name: str, description: str, difficulty: str,
                            importance_score: int = 5, learning_outcomes: str = "", material: str = ""):
        """Merge/Create a Concept node in the graph with extended properties."""
        query = """
        MERGE (c:Concept {catalog_id: $catalog_id, name: $name})
        ON CREATE SET c.description = $description,
                      c.difficulty = $difficulty,
                      c.importance_score = $importance_score,
                      c.learning_outcomes = $learning_outcomes,
                      c.material = $material,
                      c.id = $node_id
        ON MATCH SET  c.description = $description,
                      c.difficulty = $difficulty,
                      c.importance_score = $importance_score,
                      c.learning_outcomes = $learning_outcomes,
                      c.material = $material
        RETURN c
        """
        node_id = build_node_id(catalog_id, name)
        params = {
            "catalog_id": catalog_id,
            "name": name.strip(),
            "description": description.strip(),
            "difficulty": difficulty,
            "importance_score": importance_score,
            "learning_outcomes": learning_outcomes,
            "material": material,
            "node_id": node_id
        }
        self.query(query, params)

    # ── Bulk writes ──────────────────────────────────────────────────────────
    # Same Cypher as the two single-item methods above, but driven by UNWIND over
    # a parameter list so a whole approved revision is 2 statements instead of one
    # per concept and one per link.
    #
    # This is not a micro-optimisation. Neo4j here is Aura (neo4j+s://, hosted
    # region), and each self.query() opens its own session - measured at ~284ms
    # per round trip from this machine. A 79-concept / 117-link revision therefore
    # took 196 x 284ms = ~56 SECONDS, well past the frontend's 20s HTTP timeout,
    # so the coordinator saw "Failed to submit your decision" on a merge that was
    # actually still running and went on to succeed. Batched, the same merge is
    # two round trips.

    def create_concept_nodes_bulk(self, catalog_id: int, concepts: List[Dict[str, Any]]):
        """Merge many Concept nodes in a single statement. `concepts` items need
        name/description/difficulty/importance_score/learning_outcomes."""
        if not concepts:
            return
        query = """
        UNWIND $rows AS row
        MERGE (c:Concept {catalog_id: $catalog_id, name: row.name})
        ON CREATE SET c.description = row.description,
                      c.difficulty = row.difficulty,
                      c.importance_score = row.importance_score,
                      c.learning_outcomes = row.learning_outcomes,
                      c.material = row.material,
                      c.depth = row.depth,
                      c.id = row.node_id
        ON MATCH SET  c.description = row.description,
                      c.difficulty = row.difficulty,
                      c.importance_score = row.importance_score,
                      c.learning_outcomes = row.learning_outcomes,
                      c.depth = coalesce(nullIf(row.depth, ''), c.depth)
        """
        rows = [
            {
                "name": c["name"].strip(),
                "description": (c.get("description") or "").strip(),
                "difficulty": c.get("difficulty", "Medium"),
                "importance_score": c.get("importance_score", 5),
                "learning_outcomes": c.get("learning_outcomes") or "",
                "material": c.get("material") or "",
                "depth": c.get("depth") or "",
                "node_id": build_node_id(catalog_id, c["name"]),
            }
            for c in concepts
        ]
        # raise_on_error: this runs at coordinator approval - an unreachable Neo4j
        # (e.g. Aura free tier auto-paused) must fail the approval, not silently
        # no-op and leave the revision marked Approved with nothing written.
        self.query(query, {"catalog_id": catalog_id, "rows": rows}, raise_on_error=True)

    def search_concepts(self, catalog_id: int, query: str) -> List[Dict[str, Any]]:
        """Full-text search for concept nodes matching the query."""
        self._ensure_connected()
        if not self.driver:
            return []
        search_query = """
        MATCH (c:Concept {catalog_id: $catalog_id})
        WHERE toLower(c.name) CONTAINS toLower($q) OR toLower(c.description) CONTAINS toLower($q)
        RETURN c.id AS id, c.name AS name, c.difficulty AS difficulty, c.description AS description,
               c.material AS material
        ORDER BY c.importance_score DESC
        LIMIT 10
        """
        return self.query(search_query, {"catalog_id": catalog_id, "q": query})

    def delete_concept_node(self, catalog_id: int, node_id: str):
        """Delete a concept node and all connected relationships."""
        query = """
        MATCH (c:Concept {catalog_id: $catalog_id, id: $node_id})
        DETACH DELETE c
        """
        self.query(query, {"catalog_id": catalog_id, "node_id": node_id})

    def update_concept_node(self, catalog_id: int, node_id: str, name: str, description: str, difficulty: str,
                            material: Optional[str] = None):
        """Update properties of an existing concept node. `material` is only SET when
        explicitly provided, so a plain name/description/difficulty edit proposal never
        wipes out material that was generated/approved separately."""
        set_clauses = ["c.name = $name", "c.description = $description", "c.difficulty = $difficulty"]
        params = {
            "catalog_id": catalog_id,
            "node_id": node_id,
            "name": name,
            "description": description,
            "difficulty": difficulty,
        }
        if material is not None:
            set_clauses.append("c.material = $material")
            params["material"] = material
        query = f"""
        MATCH (c:Concept {{catalog_id: $catalog_id, id: $node_id}})
        SET {', '.join(set_clauses)}
        RETURN c
        """
        self.query(query, params)

    def update_concept_material(self, catalog_id: int, node_id: str, material: str):
        """Narrow, single-purpose setter for the detailed `material` field, used by the
        AI generate/edit-material approval path so those proposals don't need to carry
        name/description/difficulty just to update one field."""
        query = """
        MATCH (c:Concept {catalog_id: $catalog_id, id: $node_id})
        SET c.material = $material
        RETURN c
        """
        self.query(query, {"catalog_id": catalog_id, "node_id": node_id, "material": material})

    def get_existing_concept_names(self, catalog_id: int) -> List[str]:
        """Return all existing concept names for a catalog course (for deduplication)."""
        self._ensure_connected()
        if not self.driver:
            return []
        result = self.query(
            "MATCH (c:Concept {catalog_id: $catalog_id}) RETURN c.name AS name",
            {"catalog_id": catalog_id}
        )
        return [r["name"] for r in result]
