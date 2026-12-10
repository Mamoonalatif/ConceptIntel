"""Post-processing of one chunk's extraction result.

`_sanitize_extraction` normalises names, drops junk, merges duplicates and fixes
prerequisite/difficulty inconsistencies so the graph layer's invariants hold no matter
what the model returned; `_enforce_difficulty` is the deterministic difficulty repair.
"""
import logging
from typing import Any, Dict, List

from app.content_processing.generation_service.names import (
    _dedup_key, _is_never_a_concept, normalize_concept_name,
)

logger = logging.getLogger("conceptintel.generation")

def _sanitize_extraction(data: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize, filter and de-duplicate one chunk's extraction result.

    The prompt does the real work; this guarantees the invariants the graph layer
    depends on regardless of what the model returns:
      * every name is a single clean line (Neo4j ids are built from names)
      * no blacklisted administrative/rubric junk survives
      * a chunk never yields the same concept twice under different spellings
      * no concept is its own prerequisite, and prerequisite names are normalized
        so they actually match the concept names they refer to
    """
    concepts = data.get("concepts")
    if not isinstance(concepts, list):
        return {"concepts": []}

    kept: List[Dict[str, Any]] = []
    seen: Dict[str, Dict[str, Any]] = {}
    for c in concepts:
        if not isinstance(c, dict):
            continue
        name = normalize_concept_name(c.get("name", ""))
        if not name or len(name) < 2:
            continue
        key = _dedup_key(name)
        if not key:
            continue
        if _is_never_a_concept(name):
            logger.info("Dropped non-concept %r (administrative/rubric/filler)", name)
            continue
        # Prerequisites are normalized BEFORE the duplicate check, because the merge
        # branch below has to be able to combine two already-clean lists. Doing it
        # afterwards meant a merged duplicate copied the raw, unnormalized
        # prerequisites straight over the cleaned ones - reintroducing exactly the
        # newline-laden names and self-loops this function exists to remove.
        prereqs = c.get("prerequisites") or []
        if not isinstance(prereqs, list):
            prereqs = []
        normalized_prereqs = []
        for p in prereqs:
            pn = normalize_concept_name(p if isinstance(p, str) else "")
            if not pn or _dedup_key(pn) == key:      # drop self-loops (observed: Equilibrium -> Equilibrium)
                continue
            if _is_never_a_concept(pn):
                continue
            if pn not in normalized_prereqs:
                normalized_prereqs.append(pn)

        if key in seen:
            # Same concept twice in one response. Keep the richer description, and
            # UNION the prerequisites rather than letting one copy's list win - each
            # mention may legitimately name a different dependency.
            existing = seen[key]
            if len(c.get("description") or "") > len(existing.get("description") or ""):
                existing["description"] = c.get("description")
                for field in ("difficulty", "importance_score", "learning_outcomes"):
                    if c.get(field):
                        existing[field] = c[field]
            for pn in normalized_prereqs:
                if pn not in existing["prerequisites"]:
                    existing["prerequisites"].append(pn)
            continue

        entry = dict(c)
        entry["name"] = name
        entry["prerequisites"] = normalized_prereqs
        seen[key] = entry
        kept.append(entry)

    _enforce_difficulty(kept)
    return {"concepts": kept}


_DIFF_RANK = {"easy": 1, "medium": 2, "hard": 3}
_DIFF_NAME = {1: "Easy", 2: "Medium", 3: "Hard"}


def _enforce_difficulty(concepts: List[Dict[str, Any]]) -> None:
    """Deterministic fix for 'prerequisite harder than the concept it unlocks'.

    Normalizes every difficulty to Easy/Medium/Hard (unknown -> Medium), then raises a
    dependent concept to at least its prerequisite's level - a concept cannot be easier
    than what it requires. Only edges inside this response are visible here; the
    repair script (scripts/fix_graph.py) applies the same rule to whole stored graphs."""
    by_key = {_dedup_key(c["name"]): c for c in concepts}
    for c in concepts:
        c["difficulty"] = _DIFF_NAME[_DIFF_RANK.get(str(c.get("difficulty") or "").strip().lower(), 2)]
    for _ in range(len(concepts)):  # fixed-point; bounded so a cycle can never loop forever
        changed = False
        for c in concepts:
            for pn in c.get("prerequisites", []):
                pre = by_key.get(_dedup_key(pn))
                if pre and _DIFF_RANK[pre["difficulty"].lower()] > _DIFF_RANK[c["difficulty"].lower()]:
                    c["difficulty"] = pre["difficulty"]
                    changed = True
        if not changed:
            break
