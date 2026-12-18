"""Neo4jService mixin: PREREQUISITE relationship writes (single, bulk, delete) and the
parent/child (prerequisite/dependent) reads for one concept."""
from typing import List, Dict, Any


class PrerequisiteEdgeMixin:
    """PREREQUISITE edge operations. Relies on `self.query` / `self._ensure_connected` /
    `self.driver` from Neo4jConnectionMixin."""

    def create_prerequisite_relationship(self, catalog_id: int, source_name: str, target_name: str):
        """Create a PREREQUISITE directed relationship from source to target concept."""
        query = """
        MATCH (src:Concept {catalog_id: $catalog_id, name: $source_name})
        MATCH (tgt:Concept {catalog_id: $catalog_id, name: $target_name})
        MERGE (src)-[r:PREREQUISITE]->(tgt)
        RETURN r
        """
        params = {
            "catalog_id": catalog_id,
            "source_name": source_name.strip(),
            "target_name": target_name.strip()
        }
        self.query(query, params)

    def create_prerequisite_relationships_bulk(self, catalog_id: int, pairs: List[Dict[str, str]]):
        """Create many PREREQUISITE relationships in a single statement. `pairs`
        items need source_name/target_name. A pair naming a concept that doesn't
        exist is skipped by the MATCH, exactly as the single-item version is."""
        if not pairs:
            return
        query = """
        UNWIND $rows AS row
        MATCH (src:Concept {catalog_id: $catalog_id, name: row.source_name})
        MATCH (tgt:Concept {catalog_id: $catalog_id, name: row.target_name})
        MERGE (src)-[:PREREQUISITE]->(tgt)
        """
        rows = [
            {"source_name": p["source_name"].strip(), "target_name": p["target_name"].strip()}
            for p in pairs
        ]
        self.query(query, {"catalog_id": catalog_id, "rows": rows}, raise_on_error=True)

    def set_prerequisite_notes_bulk(self, catalog_id: int, notes: List[Dict[str, Any]]):
        """Stores why each PREREQUISITE link exists (reason, confidence 0-1, book section, needs-review flag) as
        properties on the relationship. `notes` items: concept (the dependent), prerequisite, reason, confidence,
        source, review. A pair with no matching link is skipped by the MATCH."""
        if not notes:
            return
        rows = [{"src": n["prerequisite"].strip(), "tgt": n["concept"].strip(), "reason": n.get("reason") or "",
                 "confidence": n.get("confidence"), "source": n.get("source") or "", "review": bool(n.get("review"))}
                for n in notes]
        self.query(
            """
            UNWIND $rows AS row
            MATCH (a:Concept {catalog_id: $catalog_id, name: row.src})-[r:PREREQUISITE]->(b:Concept {catalog_id: $catalog_id, name: row.tgt})
            SET r.reason = row.reason, r.confidence = row.confidence, r.source = row.source, r.needs_review = row.review
            """,
            {"catalog_id": catalog_id, "rows": rows}, raise_on_error=True)

    def create_concept_relations_bulk(self, catalog_id: int, relations: List[Dict[str, str]]):
        """Write typed concept-to-concept relations (PART_OF, EXAMPLE_OF, CONTRASTS_WITH, RELATED_TO, APPLIED_IN).
        `relations` items: {source, target, type} by concept name. One statement per type, since a Cypher
        relationship type cannot be a parameter; the type names come from a fixed allow-list, never from input."""
        allowed = ("PART_OF", "EXAMPLE_OF", "CONTRASTS_WITH", "RELATED_TO", "APPLIED_IN")
        for rtype in allowed:
            rows = [{"source": r["source"].strip(), "target": r["target"].strip()}
                    for r in relations if r.get("type") == rtype]
            if not rows:
                continue
            self.query(
                f"""
                UNWIND $rows AS row
                MATCH (a:Concept {{catalog_id: $catalog_id, name: row.source}})
                MATCH (b:Concept {{catalog_id: $catalog_id, name: row.target}})
                MERGE (a)-[:{rtype}]->(b)
                """,
                {"catalog_id": catalog_id, "rows": rows},
                raise_on_error=True,
            )

    def get_concept_relations(self, catalog_id: int, strict: bool = False) -> List[Dict[str, str]]:
        """Typed relations between a catalog's concepts as {source, target, type} (concept ids)."""
        self._ensure_connected()
        if not self.driver:
            if strict:
                raise ConnectionError("Neo4j database connection is not available.")
            return []
        rows = self.query(
            """
            MATCH (a:Concept {catalog_id: $catalog_id})-[r:PART_OF|EXAMPLE_OF|CONTRASTS_WITH|RELATED_TO|APPLIED_IN]->(b:Concept {catalog_id: $catalog_id})
            RETURN a.id AS source, b.id AS target, type(r) AS type
            """,
            {"catalog_id": catalog_id},
            raise_on_error=strict,
        )
        return [{"source": r["source"], "target": r["target"], "type": r["type"]} for r in rows]

    def delete_relationship(self, catalog_id: int, source_id: str, target_id: str):
        """Delete a specific relationship between two nodes."""
        query = """
        MATCH (src:Concept {catalog_id: $catalog_id, id: $source_id})-[r:PREREQUISITE]->(tgt:Concept {catalog_id: $catalog_id, id: $target_id})
        DELETE r
        """
        self.query(query, {"catalog_id": catalog_id, "source_id": source_id, "target_id": target_id})

    def get_concept_parents(self, catalog_id: int, node_id: str) -> List[Dict[str, Any]]:
        """Direct prerequisites of a concept - its 'parents' in teaching order.

        Edge direction in this schema is prerequisite -> dependent (see
        create_prerequisite_relationship), so a parent of X is the SOURCE of an edge
        pointing at X. Ordered by importance_score so a caller that only wants one
        parent gets the most foundational.

        Used by content generation's "generate for this concept's parent" action:
        when a student is failing X, the useful material is often about the thing X
        depends on, not about X again.
        """
        self._ensure_connected()
        if not self.driver:
            return []
        return self.query(
            """
            MATCH (parent:Concept {catalog_id: $catalog_id})-[:PREREQUISITE]->(c:Concept {catalog_id: $catalog_id, id: $node_id})
            RETURN parent.id AS id, parent.name AS name, parent.description AS description,
                   parent.difficulty AS difficulty, parent.importance_score AS importance_score
            ORDER BY parent.importance_score DESC, parent.name ASC
            """,
            {"catalog_id": catalog_id, "node_id": node_id},
        )
