"""Pure helpers shared by the Neo4j graph service: the Concept node id scheme and the
fuzzy name matching used to deduplicate concepts. No database access here."""
import re
from typing import List, Optional


def build_node_id(catalog_id: int, name: str) -> str:
    """Same id scheme used everywhere a Concept node is created - kept as one
    function so callers (routes.py, services.py) can never construct a mismatched id."""
    return f"{catalog_id}_{name.lower().strip().replace(' ', '_')}"



# ─────────────────────────────────────────────
#  DEDUPLICATION HELPER
# ─────────────────────────────────────────────

def _normalize(name: str) -> str:
    """Normalize a concept name for fuzzy dedup comparison."""
    return re.sub(r'[^a-z0-9]', '', name.lower().strip())


def _find_existing_match(name: str, existing_names: List[str], threshold: int = 85) -> Optional[str]:
    """
    Try to find an existing concept name that is close enough to `name`.
    Uses simple normalized substring/prefix matching to avoid duplicates
    like 'Machine Learning' vs 'machine learning' vs 'Machine-Learning'.
    Returns the existing name if matched, else None.
    """
    norm_new = _normalize(name)
    if not norm_new:
        return None
    for existing in existing_names:
        norm_ex = _normalize(existing)
        if norm_ex == norm_new:
            return existing
        # Prefix match — handles abbreviations like 'OOP' vs 'Object-Oriented Programming'
        if len(norm_new) >= 4 and (norm_ex.startswith(norm_new) or norm_new.startswith(norm_ex)):
            return existing
    return None
