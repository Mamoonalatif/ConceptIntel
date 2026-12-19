"""Web copy check: searches the web for a few distinctive sentences of a submission and reports pages that contain them.
Uses Google Programmable Search (free: about 100 searches a day) and runs only when a teacher clicks it for one
submission (up to MAX_QUERIES searches). It finds text that exists on public web pages; it cannot see books,
paywalled sites or AI-generated text. Needs SERPER_API_KEY (serper.dev, free signup) or GOOGLE_SEARCH_API_KEY + GOOGLE_SEARCH_CX in the backend settings."""
import logging
import re
from datetime import datetime
from typing import Dict, List, Set

import requests

from app.assignments.similarity_service import _shingles, _tokens
from app.config import settings

logger = logging.getLogger("conceptintel.webcheck")

MAX_QUERIES = 3
MIN_WORDS, MAX_WORDS = 10, 28
MATCH_OVERLAP = 0.25   # share of the sentence's word 4-grams that must show up in the result's snippet


def configured() -> bool:
    return bool(settings.SERPER_API_KEY or (settings.GOOGLE_SEARCH_API_KEY and settings.GOOGLE_SEARCH_CX))


def pick_sentences(text: str, brief_shingles: Set[str], n: int = MAX_QUERIES) -> List[str]:
    """Spread-out sentences of a sensible length that are not just the assignment question quoted back."""
    cands = []
    for s in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        s = s.strip()
        words = _tokens(s)
        if not (MIN_WORDS <= len(words) <= MAX_WORDS):
            continue
        sh = _shingles(words)
        if sh and len(sh & brief_shingles) / len(sh) > 0.5:
            continue
        cands.append(s)
    if len(cands) <= n:
        return cands
    step = len(cands) / n
    return [cands[int(i * step)] for i in range(n)]


def _search_serper(sentence: str) -> List[Dict]:
    r = requests.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": settings.SERPER_API_KEY, "Content-Type": "application/json"},
        json={"q": f'"{sentence}"', "num": 3},
        timeout=15,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Search failed ({r.status_code}): {r.text[:160]}")
    return [{"link": o.get("link"), "title": o.get("title"), "snippet": o.get("snippet")} for o in (r.json().get("organic") or [])]


def _search(sentence: str) -> List[Dict]:
    if settings.SERPER_API_KEY:
        return _search_serper(sentence)
    r = requests.get(
        "https://www.googleapis.com/customsearch/v1",
        params={"key": settings.GOOGLE_SEARCH_API_KEY, "cx": settings.GOOGLE_SEARCH_CX, "q": f'"{sentence}"', "num": 3},
        timeout=15,
    )
    if r.status_code == 403:
        raise RuntimeError("Google no longer gives new projects the Custom Search API, so this Google key cannot work. "
                           "Get a free key at serper.dev and put it in backend/.env as SERPER_API_KEY=..., then restart the backend.")
    if r.status_code != 200:
        raise RuntimeError(f"Search failed ({r.status_code}): {(r.json().get('error', {}) or {}).get('message', 'unknown error')}")
    return r.json().get("items") or []


def check_text(text: str, brief_text: str = "") -> Dict:
    """Runs the searches and returns {"checked_at", "searched", "level", "matches": [{sentence, url, title}]}."""
    brief = _shingles(_tokens(brief_text))
    sentences = pick_sentences(text, brief)
    matches = []
    for s in sentences:
        mine = _shingles(_tokens(s))
        for item in _search(s):
            snippet = _shingles(_tokens(f"{item.get('title', '')} {item.get('snippet', '')}"))
            if mine and len(mine & snippet) / len(mine) >= MATCH_OVERLAP:
                matches.append({"sentence": s, "url": item.get("link"), "title": item.get("title")})
                break
    level = "high" if len(matches) >= 2 else "medium" if matches else "none"
    return {"checked_at": datetime.utcnow().isoformat(), "searched": len(sentences), "level": level, "matches": matches,
            "note": None if sentences else "No sentences long enough to search for."}
