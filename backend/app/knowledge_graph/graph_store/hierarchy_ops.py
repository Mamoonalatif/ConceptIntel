"""Neo4jService mixin: the Chapter -> Topic -> Concept hierarchy (outline structure,
per-chapter ChapterContexts) and the per-chapter material read used by question generation."""
from typing import List, Dict, Any, Optional


class ChapterHierarchyMixin:
    """Chapter/Topic/ChapterContext operations. Relies on `self.query` /
    `self._ensure_connected` / `self.driver` from Neo4jConnectionMixin."""

    # ── Chapter -> Topic -> Concept hierarchy ────────────────────────────────
    # (:Chapter)-[:HAS_TOPIC]->(:Topic)-[:COVERS]->(:Concept)
    # (:Concept)-[:IN_CHAPTER]->(:ChapterContext)-[:OF_CHAPTER]->(:Chapter)
    # A ChapterContext holds what ONE chapter says about a concept, on top of the
    # concept's general description; a chapter that adds nothing still gets one
    # (adds_nothing=true, empty summary) so the concept<->chapter link is kept and a
    # question can be scoped to "chapter 1 only" or to every chapter.

    def merge_outline_hierarchy_bulk(self, catalog_id: int, chapters: List[Dict[str, Any]]):
        """Create/refresh Chapter and Topic nodes from the outline. `chapters` items:
        {number, title, topics: [{name}]}. Idempotent (MERGE)."""
        if not chapters:
            return
        self.query(
            """
            UNWIND $chapters AS ch
            MERGE (c:Chapter {catalog_id: $catalog_id, number: ch.number})
            SET c.title = ch.title, c.id = toString($catalog_id) + '_ch' + toString(ch.number)
            WITH c, ch
            UNWIND ch.topics AS tp
            MERGE (t:Topic {catalog_id: $catalog_id, chapter_number: ch.number, name: tp.name})
            ON CREATE SET t.extra = coalesce(tp.extra, false)
            SET t.id = toString($catalog_id) + '_ch' + toString(ch.number) + '_' + toLower(replace(tp.name, ' ', '_'))
            MERGE (c)-[:HAS_TOPIC]->(t)
            """,
            {"catalog_id": catalog_id, "chapters": chapters},
            raise_on_error=True,
        )
        # Chapters with no topics are skipped by the UNWIND above (empty list), so
        # make sure every chapter node exists on its own as well.
        self.query(
            """
            UNWIND $chapters AS ch
            MERGE (c:Chapter {catalog_id: $catalog_id, number: ch.number})
            SET c.title = ch.title, c.id = toString($catalog_id) + '_ch' + toString(ch.number)
            """,
            {"catalog_id": catalog_id, "chapters": chapters},
            raise_on_error=True,
        )

    def link_topic_concepts_bulk(self, catalog_id: int, links: List[Dict[str, Any]]):
        """Topic -COVERS-> Concept. `links` items: {chapter_number, topic_name, concept_name}."""
        if not links:
            return
        self.query(
            """
            UNWIND $rows AS row
            MATCH (t:Topic {catalog_id: $catalog_id, chapter_number: row.chapter_number, name: row.topic_name})
            MATCH (c:Concept {catalog_id: $catalog_id, name: row.concept_name})
            MERGE (t)-[:COVERS]->(c)
            """,
            {"catalog_id": catalog_id, "rows": links},
            raise_on_error=True,
        )

    def upsert_chapter_contexts_bulk(self, catalog_id: int, contexts: List[Dict[str, Any]]):
        """One ChapterContext per (concept, chapter). `contexts` items:
        {concept_name, chapter_number, summary, learning_outcomes, adds_nothing}.
        Re-running for the same chapter replaces that chapter's context only."""
        if not contexts:
            return
        self.query(
            """
            UNWIND $rows AS row
            MATCH (c:Concept {catalog_id: $catalog_id, name: row.concept_name})
            MATCH (ch:Chapter {catalog_id: $catalog_id, number: row.chapter_number})
            MERGE (cc:ChapterContext {catalog_id: $catalog_id, concept_name: row.concept_name, chapter_number: row.chapter_number})
            SET cc.summary = row.summary, cc.learning_outcomes = row.learning_outcomes,
                cc.adds_nothing = row.adds_nothing,
                cc.evidence = coalesce(row.evidence, ''), cc.evidence_section = coalesce(row.evidence_section, '')
            MERGE (c)-[:IN_CHAPTER]->(cc)
            MERGE (cc)-[:OF_CHAPTER]->(ch)
            """,
            {"catalog_id": catalog_id, "rows": contexts},
            raise_on_error=True,
        )

    def get_chapter_contexts(self, catalog_id: int, concept_names: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Existing ChapterContexts (all of the catalog's, or only for `concept_names`)."""
        self._ensure_connected()
        if not self.driver:
            return []
        return self.query(
            """
            MATCH (cc:ChapterContext {catalog_id: $catalog_id})
            WHERE $names IS NULL OR cc.concept_name IN $names
            RETURN cc.concept_name AS concept_name, cc.chapter_number AS chapter_number,
                   cc.summary AS summary, cc.learning_outcomes AS learning_outcomes,
                   cc.adds_nothing AS adds_nothing, cc.evidence AS evidence,
                   cc.evidence_section AS evidence_section
            ORDER BY cc.concept_name, cc.chapter_number
            """,
            {"catalog_id": catalog_id, "names": concept_names},
        )

    def get_catalog_hierarchy(self, catalog_id: int, strict: bool = False) -> List[Dict[str, Any]]:
        """Chapters -> topics -> concepts, in outline order. Concepts carry this
        chapter's context. Chapters/topics with no concepts yet are still returned."""
        self._ensure_connected()
        if not self.driver:
            if strict:
                raise ConnectionError("Neo4j database connection is not available.")
            return []
        rows = self.query(
            """
            MATCH (ch:Chapter {catalog_id: $catalog_id})
            OPTIONAL MATCH (ch)-[:HAS_TOPIC]->(t:Topic)
            OPTIONAL MATCH (t)-[:COVERS]->(c:Concept)
            OPTIONAL MATCH (c)-[:IN_CHAPTER]->(cc:ChapterContext {chapter_number: ch.number})
            RETURN ch.number AS chapter_number, ch.title AS chapter_title,
                   t.name AS topic, t.extra AS topic_extra, c.id AS concept_id, c.name AS concept_name,
                   cc.summary AS summary, cc.adds_nothing AS adds_nothing,
                   cc.evidence AS evidence, cc.evidence_section AS evidence_section
            ORDER BY ch.number
            """,
            {"catalog_id": catalog_id},
            raise_on_error=strict,
        )
        chapters: Dict[int, Dict[str, Any]] = {}
        for r in rows:
            ch = chapters.setdefault(
                r["chapter_number"], {"number": r["chapter_number"], "title": r["chapter_title"], "topics": {}}
            )
            if r["topic"] is None:
                continue
            topic = ch["topics"].setdefault(r["topic"], {"name": r["topic"], "extra": bool(r.get("topic_extra")), "concepts": []})
            if r["concept_name"] is not None:
                topic["concepts"].append({
                    "id": r["concept_id"], "name": r["concept_name"],
                    "chapter_summary": r["summary"] or "", "adds_nothing": bool(r["adds_nothing"]),
                    "evidence": r.get("evidence") or "", "evidence_section": r.get("evidence_section") or "",
                })
        return [
            {"number": ch["number"], "title": ch["title"], "topics": list(ch["topics"].values())}
            for ch in sorted(chapters.values(), key=lambda c: c["number"])
        ]

    def get_concept_material_by_chapter(
        self, catalog_id: int, node_id: str, chapter_numbers: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        """What question generation should read for a concept: the general description
        plus the per-chapter contexts, optionally limited to some chapters (None = all)."""
        self._ensure_connected()
        if not self.driver:
            return {}
        rows = self.query(
            """
            MATCH (c:Concept {catalog_id: $catalog_id, id: $node_id})
            OPTIONAL MATCH (c)-[:IN_CHAPTER]->(cc:ChapterContext)
            WHERE $chapters IS NULL OR cc.chapter_number IN $chapters
            RETURN c.name AS name, c.description AS description,
                   collect({chapter_number: cc.chapter_number, summary: cc.summary,
                            learning_outcomes: cc.learning_outcomes, adds_nothing: cc.adds_nothing,
                            evidence: cc.evidence, evidence_section: cc.evidence_section}) AS contexts
            """,
            {"catalog_id": catalog_id, "node_id": node_id, "chapters": chapter_numbers},
        )
        if not rows:
            return {}
        row = rows[0]
        row["contexts"] = sorted(
            (c for c in row["contexts"] if c.get("chapter_number") is not None),
            key=lambda c: c["chapter_number"],
        )
        return row
