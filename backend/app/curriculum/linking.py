"""Decides, for each concept a chapter wants, whether it already exists in the graph.

Before any new Concept is created it is looked up in three steps, cheapest first:

  1. Same name after normalising case, punctuation and plurals   -> link.
  2. Embedding cosine similarity of "name. description":
        >= high  -> link
        >= low   -> ask the model "same concept?" for this one borderline pair
        <  low   -> new
  3. A concept accepted as NEW joins the pool immediately, so a later chapter in the
     same run that wants the same idea links to it instead of creating a twin.

`embed` and `judge` are injected so the decision logic is testable without a model.
If embedding fails (no key, provider down) only step 1 runs: duplicates are then
possible but the run is not blocked - same trade-off as the existing semantic dedup.
"""
import logging
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

import numpy as np

from app.content_processing.generation_service import _dedup_key

logger = logging.getLogger("conceptintel.curriculum.linking")

EmbedFn = Callable[[List[str]], List[List[float]]]
# judge(candidate_text, existing_text) -> True if they are the same concept
JudgeFn = Callable[["Entry", "Entry"], bool]

DEFAULT_LOW_THRESHOLD = 0.72


@dataclass
class Entry:
    name: str
    description: str = ""

    def text(self) -> str:
        return f"{self.name.strip()}. {(self.description or '').strip()}".strip(". ").strip()


def link_candidates(
    candidates: List[Entry],
    pool: List[Entry],
    embed: Optional[EmbedFn],
    judge: Optional[JudgeFn],
    high: float,
    low: float = DEFAULT_LOW_THRESHOLD,
) -> Dict[str, Optional[str]]:
    """Maps each candidate name -> the pool concept it should link to, or None if it
    is genuinely new. `pool` is the existing graph; accepted-new candidates are added
    to a private copy as the loop runs. Candidate names must be unique."""
    pool = list(pool)
    result: Dict[str, Optional[str]] = {}

    vectors: List[List[float]] = []
    cand_vectors: List[List[float]] = []
    use_embeddings = embed is not None
    if use_embeddings:
        try:
            vectors = embed([e.text() for e in pool]) if pool else []
            cand_vectors = embed([c.text() for c in candidates]) if candidates else []
        except Exception as e:  # noqa: BLE001 - best effort, see module docstring
            logger.warning("Concept linking: embeddings unavailable, using name matching only (%s)", e)
            use_embeddings = False

    keys: Dict[str, str] = {_dedup_key(e.name): e.name for e in pool}

    for i, cand in enumerate(candidates):
        key = _dedup_key(cand.name)
        match: Optional[str] = keys.get(key)

        if match is None and use_embeddings and vectors:
            sims = np.asarray(vectors, dtype=np.float32) @ np.asarray(cand_vectors[i], dtype=np.float32)
            best = int(np.argmax(sims))
            score = float(sims[best])
            if score >= high:
                match = pool[best].name
            elif score >= low and judge is not None:
                try:
                    if judge(cand, pool[best]):
                        match = pool[best].name
                except Exception as e:  # noqa: BLE001
                    logger.warning("Concept linking: judge failed for %r vs %r (%s) - treating as new",
                                   cand.name, pool[best].name, e)

        if match is not None and match != cand.name:
            logger.info("Concept linking: %r -> existing %r", cand.name, match)
        result[cand.name] = match
        if match is None:
            pool.append(cand)
            keys[key] = cand.name
            if use_embeddings:
                vectors.append(cand_vectors[i])
    return result
