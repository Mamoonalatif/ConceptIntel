"""Splits one uploaded file's text into the chapters the teacher said it contains.

The teacher declares WHICH chapters a file covers (taken from the approved outline);
this module finds WHERE each one starts. It scans the text line by line while
remembering which chapter it is currently in, so every character ends up owned by
exactly one declared chapter and "chapter 3 has started" is always known.

Pure logic - no database, no AI - so it is cheap to run and easy to test.

Rules, in the order they matter:
  * One declared chapter -> the whole file is that chapter. No scanning, no guessing.
  * Several declared chapters -> a line is a chapter heading if it looks like
    "Chapter 3 ...", "3. Boolean Algebra" or is (almost) the outline's chapter title.
  * Running page headers repeat the same heading on every page: consecutive hits for
    the same chapter collapse into the first.
  * A table of contents lists several headings within a few lines of each other: any
    cluster of headings closer together than MIN_SEGMENT_CHARS is discarded.
  * Chapters only move forward. A line like "see Chapter 1" deep inside chapter 4
    cannot send the scanner backwards.
  * A declared chapter whose heading is never found is reported as "unresolved"
    instead of being guessed, so the teacher can fix it rather than have concepts
    filed under the wrong chapter.
"""
import difflib
import re
from functools import lru_cache
from dataclasses import dataclass
from typing import Dict, List, Optional

# Closer together than this, two chapter headings are a table of contents, not chapters.
MIN_SEGMENT_CHARS = 400
# A heading is a short line; a long line that merely starts with "Chapter 2" is prose.
MAX_HEADING_LINE_CHARS = 100
_TITLE_MATCH_RATIO = 0.85

_PREFIX = re.compile(r"^\s*(?:chapter|ch\.?|unit|module|lecture)\s*0*(\d+)\b[\s.:)\-–—]*(.*)$", re.I)
_NUMBERED = re.compile(r"^\s*0*(\d+)[.):\-–—]\s+(.*)$")
_NON_WORD = re.compile(r"[^a-z0-9 ]+")


@dataclass
class ChapterRef:
    """A declared chapter: its db id, its number in the outline and its title."""
    id: int
    number: int
    title: str


@dataclass
class Segment:
    chapter_id: int
    start_char: Optional[int]
    end_char: Optional[int]
    method: str  # "whole_file" | "heading" | "unresolved"


@lru_cache(maxsize=4096)
def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", _NON_WORD.sub(" ", (s or "").lower())).strip()


def _title_matches(rest: str, title: str) -> bool:
    a, b = _norm(rest), _norm(title)
    if not a or not b:
        return False
    if a == b:
        return True
    # Same answer as the plain `ratio() >= threshold and len(a) <= len(b) + 25`, but the cheap checks come first.
    # A 2.3M-character book has ~50k lines, each compared with every chapter title; running the full fuzzy
    # comparison on every pair took ~49s, which is longer than the request is allowed to take. quick_ratio() and
    # real_quick_ratio() are upper bounds of ratio(), so rejecting on them can never reject a true match.
    if len(a) > len(b) + 25:
        return False
    sm = difflib.SequenceMatcher(None, a, b)
    if sm.real_quick_ratio() < _TITLE_MATCH_RATIO or sm.quick_ratio() < _TITLE_MATCH_RATIO:
        return False
    return sm.ratio() >= _TITLE_MATCH_RATIO


def _match_heading(line: str, chapters: List[ChapterRef]) -> Optional[int]:
    """Index into `chapters` if this line is a heading for one of them, else None."""
    stripped = line.strip()
    if not stripped or len(stripped) > MAX_HEADING_LINE_CHARS or stripped.endswith((",", ";")):
        return None
    # "Chapter 2 introduced gates." is a sentence, not a heading.
    if stripped.endswith(".") and len(stripped.split()) > 6:
        return None

    m = _PREFIX.match(stripped)
    if m:
        number, rest = int(m.group(1)), m.group(2)
        for i, c in enumerate(chapters):
            if c.number == number and (not rest.strip() or len(rest) <= MAX_HEADING_LINE_CHARS):
                return i
        # "Chapter 3: Boolean Algebra" where the book numbers it differently from the outline
        for i, c in enumerate(chapters):
            if _title_matches(rest, c.title):
                return i
        return None

    m = _NUMBERED.match(stripped)
    if m:
        number, rest = int(m.group(1)), m.group(2)
        for i, c in enumerate(chapters):
            if _title_matches(rest, c.title):
                return i
        return None

    for i, c in enumerate(chapters):
        if _title_matches(stripped, c.title):
            return i
    return None


def _candidates(text: str, chapters: List[ChapterRef]) -> List[tuple]:
    """(char_offset, chapter_index) for every line that looks like a chapter heading."""
    found, pos = [], 0
    for line in text.splitlines(keepends=True):
        idx = _match_heading(line, chapters)
        if idx is not None:
            found.append((pos, idx))
        pos += len(line)
    return found


def _drop_toc_clusters(cands: List[tuple]) -> List[tuple]:
    """Removes runs of headings packed closer than MIN_SEGMENT_CHARS (a table of
    contents). The element that ends a run is part of the cluster too: in a TOC the
    last entry is followed by a long gap, but it is still a TOC entry."""
    n = len(cands)
    # A TOC runs through increasing chapters; when the index stops increasing (3 -> 1)
    # the real body has begun, even if it starts right after the contents page.
    close = [
        i + 1 < n and cands[i + 1][1] > cands[i][1] and cands[i + 1][0] - cands[i][0] < MIN_SEGMENT_CHARS
        for i in range(n)
    ]
    drop = set()
    i = 0
    while i < n:
        if close[i]:
            j = i
            while j < n and close[j]:
                j += 1
            # elements i..j (j is the terminator) form one cluster
            drop.update(range(i, min(j, n - 1) + 1))
            i = j + 1
        else:
            i += 1
    return [c for k, c in enumerate(cands) if k not in drop]


def segment_text(text: str, chapters: List[ChapterRef]) -> List[Segment]:
    """Assigns text ranges to the declared chapters (given in outline order)."""
    chapters = sorted(chapters, key=lambda c: c.number)
    if not chapters:
        return []
    if len(chapters) == 1:
        return [Segment(chapters[0].id, 0, len(text), "whole_file")]

    cands = _drop_toc_clusters(_candidates(text, chapters))

    # Forward-only, one start per chapter: this is the "which chapter am I in" memory.
    starts: List[tuple] = []
    current = -1
    for pos, idx in cands:
        if idx > current:
            starts.append((pos, idx))
            current = idx
        # idx == current: running header repeat; idx < current: a back-reference - ignore

    by_idx: Dict[int, tuple] = {}
    for k, (pos, idx) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(text)
        by_idx[idx] = (pos, end)

    return [
        Segment(c.id, *by_idx[i], "heading") if i in by_idx else Segment(c.id, None, None, "unresolved")
        for i, c in enumerate(chapters)
    ]


def chapter_text(text: str, segment: Segment) -> str:
    """The slice of `text` a resolved segment covers ('' for an unresolved one)."""
    if segment.start_char is None or segment.end_char is None:
        return ""
    return text[segment.start_char:segment.end_char]
