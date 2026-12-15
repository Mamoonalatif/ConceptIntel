"""Finds the real chapters of a whole-book PDF and maps the teacher's outline chapters onto them.

Two separate jobs:
  1. `find_book_chapters(text)` - pure text scan, no AI. Lists the book's own chapters (number, title, start).
  2. `propose_mapping(outline, book_chapters)` - the AI suggests which book chapter covers each outline chapter.
     The teacher confirms or corrects the suggestion; nothing is generated from a guess.

Why this exists: an outline's chapter numbers and titles rarely match a textbook's ("Making Decisions" is chapter 3 in
the outline but chapter 4 in the book), and a book's table of contents lists every title a few hundred characters
apart, which fooled the heading scanner in segmenter.py.
"""
import re
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

MIN_CHAPTER_CHARS = 5000        # a real chapter is far longer; table-of-contents entries are ~500 chars apart
MAX_BOOK_CHAPTERS = 120

# "CHAPTER 1 Introduction ...", "Chapter 4 Making Decisions", and running page headers such as
# "196 Chapter 4 Making Decisions" or "Chapter 4 Making Decisions 197" (page number before/after).
_HEADING = re.compile(
    r"^\s*(?:\d{1,4}\s+)?chapter\s+0*(\d{1,3})\s+([A-Za-z][^\n]{2,90}?)\s*(?:\d{1,4})?\s*$", re.I)
_NON_WORD = re.compile(r"[^a-z0-9]+")


@dataclass
class BookChapter:
    number: int
    title: str
    start_char: int
    end_char: int = 0


def _key(title: str) -> str:
    return _NON_WORD.sub(" ", title.lower()).strip()


def find_book_chapters(text: str) -> List[BookChapter]:
    hits = []   # (position, number, title)
    pos = 0
    for line in text.split("\n"):
        m = _HEADING.match(line)
        if m and not line.rstrip().endswith((".", ",", ";")):
            hits.append((pos + (len(line) - len(line.lstrip())), int(m.group(1)), m.group(2).strip()))
        pos += len(line) + 1
    if not hits:
        return []

    # Running headers repeat a chapter's title on every page, so the real title is the most common one per number.
    title_votes: Dict[int, Counter] = {}
    for _, n, t in hits:
        title_votes.setdefault(n, Counter())[_key(t)] += 1
    best = {n: v.most_common(1)[0][0] for n, v in title_votes.items()}

    chosen: List[BookChapter] = []
    last_start = -1
    for n in sorted(best):
        for i, (p, num, title) in enumerate(hits):
            if num != n or _key(title) != best[n] or p <= last_start:
                continue
            # A table-of-contents entry is followed by the NEXT chapter's entry within a few hundred characters.
            nxt = next((q for q, m2, _ in hits[i + 1:] if m2 != n), None)
            if nxt is not None and nxt - p < MIN_CHAPTER_CHARS:
                continue
            chosen.append(BookChapter(n, title, p))
            last_start = p
            break
    chosen.sort(key=lambda c: c.start_char)
    for a, b in zip(chosen, chosen[1:]):
        a.end_char = b.start_char
    if chosen:
        chosen[-1].end_char = len(text)
    return chosen[:MAX_BOOK_CHAPTERS]


MAP_PROMPT = """You match a teacher's course outline to the chapters of a textbook.

The outline lists chapters with their topics. The book's own chapters are listed with their numbers and titles.
Numbers and titles often differ between the two. Judge by what the chapter is about, using the outline's topics.

Return JSON only: {"mapping": [{"outline_chapter": <outline number>, "book_chapters": [<book chapter numbers>]}]}
Rules:
- An outline chapter can need SEVERAL book chapters (e.g. an outline chapter on "Functions and Recursion" needs the
  book's functions chapter and its recursion chapter). List every book chapter that teaches its topics, in book order.
  Do not add a book chapter just because it is nearby; each one must really cover some of the outline chapter's topics.
- One book chapter can also serve several outline chapters.
- Use only book chapter numbers from the list. Use an empty list when the book has no chapter that covers the outline
  chapter. When unsure, leave it out rather than guess."""


def propose_mapping(
    outline: List[Dict], book: List[BookChapter], llm: Optional[Callable[[str, str], Dict]] = None,
) -> Dict[int, List[int]]:
    """{outline chapter id: [book chapter numbers]} (empty list = not in this book). `outline` = [{id, number,
    title, topics}]."""
    valid = {b.number for b in book}
    if not valid:
        return {c["id"]: [] for c in outline}
    if llm is None:
        from app.curriculum.llm import call_json
        llm = lambda system, user: call_json(system, user, max_tokens=2000)   # noqa: E731
    outline_txt = "\n".join(
        f"Outline chapter {c['number']}: {c['title']} - topics: " + "; ".join((c.get("topics") or [])[:8]) for c in outline)
    book_txt = "\n".join(f"Book chapter {b.number}: {b.title}" for b in book)
    try:
        raw = llm(MAP_PROMPT, f"OUTLINE:\n{outline_txt}\n\nBOOK CHAPTERS:\n{book_txt}")
    except Exception:
        raw = {}
    by_number = {c["number"]: c["id"] for c in outline}
    out: Dict[int, List[int]] = {c["id"]: [] for c in outline}
    for row in (raw.get("mapping") if isinstance(raw, dict) else None) or []:
        try:
            cid = by_number.get(int(row.get("outline_chapter")))
            wanted = row.get("book_chapters")
            if wanted is None and row.get("book_chapter") is not None:     # tolerate the single-number form
                wanted = [row.get("book_chapter")]
            nums = [int(n) for n in (wanted or [])]
        except (TypeError, ValueError, AttributeError):
            continue
        if cid is not None:
            out[cid] = sorted({n for n in nums if n in valid})   # an invented number is dropped, never trusted
    return out


def ranges_for(chapters: List[BookChapter], numbers: List[int]) -> List[tuple]:
    """(start, end) ranges covering the chosen book chapters. Chapters that sit next to each other in the book merge
    into one range; separate ones stay separate ranges."""
    chosen = sorted((c for c in chapters if c.number in set(numbers)), key=lambda c: c.start_char)
    out: List[list] = []
    for c in chosen:
        if out and out[-1][1] == c.start_char:
            out[-1][1] = c.end_char
        else:
            out.append([c.start_char, c.end_char])
    return [tuple(r) for r in out]
