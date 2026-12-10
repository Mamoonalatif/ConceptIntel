"""Graph revision workflow, step 1 - computing the diff: aggregates concepts extracted by the
generation model, dedupes them lexically and semantically (embeddings) against each other and the
live Neo4j graph, and returns a GraphDiff preview. Nothing is written to Neo4j here."""
import logging
from typing import Any, Dict, List, Optional

import numpy as np

from app.config import settings
from app.knowledge_graph.services import neo4j_service, _find_existing_match
from app.content_processing.schemas import GraphDiff, ConceptDiffItem
from app.rag.embeddings import embed_texts

logger = logging.getLogger("conceptintel.graph_revision")


def _semantic_text(name: str, description: str) -> str:
    """Builds the "name. description" string that is embedded for semantic comparison."""
    return f"{name.strip()}. {(description or '').strip()}".strip(". ").strip()


def _semantic_dedup(
    items: List[ConceptDiffItem], existing_nodes: List[Dict[str, Any]],
) -> tuple[List[ConceptDiffItem], Dict[str, str]]:
    """Catches same-meaning concepts phrased differently - e.g. "Derivative" vs
    "Differentiation" - which the lexical/normalized check in compute_diff's phase 1
    cannot: that one only matches spelling/casing/punctuation variants of the SAME
    wording, not different wording for the same idea.

    Embeds each surviving candidate's "name. description" and compares it, via
    cosine similarity, against a pool that starts as the existing graph's own
    concepts and grows with every candidate accepted as genuinely new - so a
    duplicate pair that both appear for the first time in this same run (two
    different chunks, two different wordings) is caught too, not just duplicates
    of something already in the graph.

    Returns (kept_items, remap) where `remap` maps a dropped candidate's name to
    the existing/earlier concept it was merged into - the caller uses this to
    repoint name_mapping (and therefore prerequisite resolution) at the survivor.
    Best-effort: if embedding fails (e.g. no API key configured), every candidate
    is kept as-is rather than blocking the whole pipeline run over dedup quality.
    """
    if not items:
        return items, {}

    existing_texts = [_semantic_text(n.get("name", ""), n.get("description", "") or "") for n in existing_nodes]
    existing_pool_names = [n.get("name", "") for n in existing_nodes]
    candidate_texts = [_semantic_text(i.name, i.description) for i in items]

    try:
        existing_vectors = embed_texts(existing_texts) if existing_texts else []
        candidate_vectors = embed_texts(candidate_texts)
    except Exception as e:
        logger.warning(f"Semantic dedup skipped (embedding failed): {e}")
        return items, {}

    pool_vectors: List[List[float]] = list(existing_vectors)
    pool_names: List[str] = list(existing_pool_names)
    kept: List[ConceptDiffItem] = []
    remap: Dict[str, str] = {}
    threshold = settings.CONCEPT_SEMANTIC_DEDUP_THRESHOLD

    for item, vec in zip(items, candidate_vectors):
        match_name: Optional[str] = None
        if pool_vectors:
            sims = np.asarray(pool_vectors, dtype=np.float32) @ np.asarray(vec, dtype=np.float32)
            best_idx = int(np.argmax(sims))
            if float(sims[best_idx]) >= threshold:
                match_name = pool_names[best_idx]

        if match_name and match_name != item.name:
            logger.info(f"Semantic dedup: '{item.name}' merged into existing/earlier '{match_name}'")
            remap[item.name] = match_name
        else:
            kept.append(item)
            pool_vectors.append(vec)
            pool_names.append(item.name)

    return kept, remap


def compute_diff(catalog_id: int, chunk_extractions: List[Dict[str, Any]]) -> GraphDiff:
    """
    Aggregates concepts extracted (by the generation model) across all chunks of one pipeline run,
    dedupes them against each other AND against what's already in the catalog's
    live Neo4j graph, and returns a diff describing what would change if approved.
    Nothing is written to Neo4j here - this is a preview only.

    Two dedup passes, deliberately in this order:
      1. Lexical (name-only, via _find_existing_match) - cheap, catches spelling/
         casing/punctuation variants of the SAME wording.
      2. Semantic (via _semantic_dedup, embeddings) - catches same-MEANING concepts
         phrased with different wording, which pass 1 cannot see at all since it
         never looks at descriptions.
    """
    existing_nodes = neo4j_service.get_catalog_graph(catalog_id).get("nodes", [])
    existing_names = [n.get("name", "") for n in existing_nodes]
    seen_in_this_run: List[str] = []
    items: List[ConceptDiffItem] = []
    new_count = 0
    matched_count = 0
    relationship_count = 0

    # Phase 1: dedupe concepts across chunks and against the existing graph (lexical)
    name_mapping: Dict[str, str] = {}
    for extraction in chunk_extractions:
        for concept in extraction.get("concepts", []):
            raw_name = concept.get("name", "").strip()
            if not raw_name:
                continue

            matched = _find_existing_match(raw_name, existing_names) or _find_existing_match(raw_name, seen_in_this_run)
            if matched:
                name_mapping[raw_name] = matched
                matched_count += 1
                continue

            canonical = raw_name
            name_mapping[raw_name] = canonical
            seen_in_this_run.append(canonical)
            new_count += 1

            items.append(ConceptDiffItem(
                name=canonical,
                description=concept.get("description", "")[:500],
                difficulty=concept.get("difficulty", "Medium"),
                importance_score=concept.get("importance_score", 5),
                learning_outcomes=concept.get("learning_outcomes", "")[:300],
                prerequisites=[],  # filled in phase 2
                is_new=True,
            ))

    # Phase 1b: dedupe the survivors again, semantically this time
    items, semantic_remap = _semantic_dedup(items, existing_nodes)
    if semantic_remap:
        new_count -= len(semantic_remap)
        matched_count += len(semantic_remap)
        for raw_name, canonical in list(name_mapping.items()):
            if canonical in semantic_remap:
                name_mapping[raw_name] = semantic_remap[canonical]

    # Phase 2: resolve prerequisite links against the canonical names decided above
    item_by_name = {item.name: item for item in items}
    all_known = existing_names + seen_in_this_run
    for extraction in chunk_extractions:
        for concept in extraction.get("concepts", []):
            raw_name = concept.get("name", "").strip()
            canonical = name_mapping.get(raw_name)
            if not canonical or canonical not in item_by_name:
                continue  # matched an already-existing concept - no new node to attach prereqs to

            for prereq_raw in concept.get("prerequisites", []):
                prereq_canonical = name_mapping.get(prereq_raw) or _find_existing_match(prereq_raw, all_known)
                if prereq_canonical and prereq_canonical != canonical:
                    if prereq_canonical not in item_by_name[canonical].prerequisites:
                        item_by_name[canonical].prerequisites.append(prereq_canonical)
                        relationship_count += 1

    return GraphDiff(
        concepts=items,
        new_concept_count=new_count,
        matched_existing_count=matched_count,
        new_relationship_count=relationship_count,
    )
