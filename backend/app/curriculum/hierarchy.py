"""Hierarchical (Chapter -> Topic -> Concept) concept generation.

Input:  the approved outline structure + the text of each chapter the teacher uploaded.
Output: a GraphDiff carrying new concepts, Topic-COVERS-Concept links and one
        ChapterContext per (concept, chapter) - reviewed and approved like any other
        revision before it touches Neo4j.

Per chapter, in outline order:
  1. extract   - the model reads the chapter's text and returns concepts, each filed
                 under one of THAT chapter's outline topics, with notes on what this
                 chapter specifically says about it.
  2. link      - each concept is looked up in the graph (linking.link_candidates):
                 reuse the existing concept if it is there, otherwise create it.
  3. contexts  - a NEW concept's chapter context is the chapter's notes. A concept
                 re-used from the graph / an earlier chapter gets only what is NEW
                 here; if nothing is, its context is empty but still recorded.

Concepts are never created for a chapter that has no uploaded text, and topics are
never created at all - they come from the outline.
"""
import difflib
import hashlib
import json
import os
import re
import tempfile
import logging
from typing import Any, Callable, Dict, List, Optional

from app.config import settings
from app.content_processing.generation_service import (
    _dedup_key, _is_never_a_concept, _sanitize_extraction, normalize_concept_name,
)
from app.content_processing.schemas import RELATION_TYPES
from app.content_processing.schemas import (
    ChapterContextItem, ConceptDiffItem, ConceptRelationItem, GraphDiff, OutlineChapterItem, OutlineTopicItem, PrerequisiteNote,
    TopicConceptLink,
)
from app.curriculum import linking
from app.curriculum.llm import call_json
from app.observability import trace_ai_call
from app.rag.chunking import chunk_document

logger = logging.getLogger("conceptintel.curriculum.hierarchy")

MAX_NOTES_CHARS = 1200
# Concept extraction needs paragraphs of context, not the 450-token retrieval-sized pieces: with those a
# 150k-character chapter took ~115 AI calls. ~1200 tokens needs well under half the calls, and keeps each reply short enough not to time out.
EXTRACT_CHUNK_TOKENS = 1200
EXTRACT_MIN_CHUNK_TOKENS = 400
DELTA_BATCH_SIZE = 12

EXTRACT_PROMPT = """You are a senior curriculum architect extracting the concepts taught in ONE chapter of the course "{course_name}".

Chapter {number}: {title}
Topics listed for this chapter in the university outline (use these EXACTLY):
{topics}

The text may come from OCR; silently fix obvious OCR/typo noise.

For every distinct concept this text actually TEACHES, return:
  - topic: the ONE outline topic above it belongs under, copied exactly. Pick the best
    fit. Only if the concept clearly belongs under NONE of them (the book teaches something
    the outline does not list), return topic "NOT IN OUTLINE" and add "suggested_topic": a
    short Title Case topic name for it. Never force a concept under a topic it does not fit.
  - name: canonical Title Case noun phrase on a single line (the standard textbook term).
  - description: general 1-2 sentence explanation of what the concept IS, valid for the
    whole course (not specific to this chapter).
  - chapter_notes: 2-5 sentences on what THIS chapter specifically says about it -
    definitions, rules, formulas, worked examples, restrictions it introduces.
  - difficulty: Easy|Medium|Hard for a student of this course; importance_score 1-10.
  - learning_outcomes: "After studying this, students will be able to..."
  - prerequisites: names of concepts a student must already understand (STRICT
    dependency, not mere order or relatedness; empty is common and fine). May name
    concepts from this response or from the existing list below, spelled exactly.
  - relations: other kinds of link to concepts in this response or the existing list
    (spelled exactly), each {{"type": ..., "target": ...}}. Types: PART_OF (this concept is
    a component of the target), EXAMPLE_OF (this concept is a specific instance of the
    target), CONTRASTS_WITH (a commonly confused or opposite alternative to the target),
    APPLIED_IN (this concept is mainly used when doing the target),
    RELATED_TO (strongly connected but none of the above). Only links the text supports;
    empty is common and fine. Never repeat a prerequisite as a relation.

Do NOT return: administrative/bibliographic text (credit hours, authors, editions),
assessment vocabulary, bare discipline names, "Introduction/Overview/Summary", exercise
numbers, figure/table labels. Returning {{"concepts": []}} is correct for text with no
teachable subject matter. One idea = one entry (merge reworded variants). A concept is
roughly one textbook section: assessable by a few questions.
{existing_block}
Respond ONLY with JSON ("suggested_topic" only when topic is "NOT IN OUTLINE"):
{{"concepts": [{{"topic": "...", "suggested_topic": "", "name": "...", "description": "...", "chapter_notes": "...",
"difficulty": "Medium", "importance_score": 7, "learning_outcomes": "...", "prerequisites": [],
"relations": [{{"type": "PART_OF", "target": "..."}}]}}]}}"""

JUDGE_PROMPT = """Two items from the same university course. Are they the SAME concept - the same idea a
student would learn once and be tested on once - even if worded differently?
("Derivative" and "Differentiation": same. "Derivative" and "Partial Derivative": different.
 "Stack" and "Queue": different.) Respond ONLY with JSON: {"same": true} or {"same": false}"""

DELTA_PROMPT = """A concept already exists in a course's knowledge graph. A new chapter also covers it.
For each item you get what is ALREADY KNOWN about the concept and what the new chapter says.
Return ONLY the genuinely NEW information the chapter adds: new rules, extensions, formulas,
restrictions, different cases or notable examples. Do not repeat anything already known.
If the chapter adds nothing new, return an empty string.

Respond ONLY with JSON: {"results": [{"id": 0, "new_info": "..."}]} (use "" when nothing is new; one entry per id)."""


# ── step 1: extraction ───────────────────────────────────────────────────────

NOT_IN_OUTLINE = "not in outline"


def _clean_topic_name(raw: str) -> str:
    """A single-line, trimmed topic name (the AI's suggestion for an extra topic)."""
    return " ".join((raw or "").split())[:80]


def _match_topic(raw: str, topics: List[str]) -> Optional[str]:
    """The outline topic a model-returned topic string refers to (exact, then fuzzy)."""
    if not topics:
        return None
    norm = {_dedup_key(t): t for t in topics}
    key = _dedup_key(raw or "")
    if key in norm:
        return norm[key]
    close = difflib.get_close_matches(key, list(norm), n=1, cutoff=0.6)
    return norm[close[0]] if close else None


def _merge_chunk_results(chunk_results: List[Dict[str, Any]], topics: List[str]) -> List[Dict[str, Any]]:
    """Merges per-chunk extractions of one chapter: the same concept in two chunks is
    one concept (richer description, joined notes, union of prerequisites). Topic is
    snapped to the outline's topics; a concept whose topic cannot be matched takes the
    topic of its first sibling rather than being dropped."""
    merged: Dict[str, Dict[str, Any]] = {}
    for result in chunk_results:
        for c in result.get("concepts", []):
            key = _dedup_key(c["name"])
            raw_topic = _clean_topic_name(c.get("topic", ""))
            suggested = _clean_topic_name(c.get("suggested_topic", ""))
            is_sentinel = raw_topic.lower() == NOT_IN_OUTLINE
            topic = None if is_sentinel else _match_topic(raw_topic, topics)
            extra = False
            if topic is None:
                # Not an outline topic: the book teaches something the outline lacks. Keep it under a NEW
                # topic flagged "extra" for the teacher instead of forcing it under an unrelated one.
                # Only when the model explicitly said "NOT IN OUTLINE" AND named a topic - a garbled topic string
                # is not evidence of a real new topic, so it falls back to an outline topic below.
                proposed_match = _match_topic(suggested, topics) if suggested else None
                if proposed_match:
                    topic = proposed_match
                elif is_sentinel and suggested:
                    topic, extra = suggested, True
            notes = (c.get("chapter_notes") or "").strip()
            if key not in merged:
                merged[key] = dict(c, topic=topic, extra_topic=extra, chapter_notes=notes)
                continue
            m = merged[key]
            if not m.get("evidence") and c.get("evidence"):
                m["evidence"], m["evidence_section"] = c["evidence"], c.get("evidence_section", "")
            if len(c.get("description") or "") > len(m.get("description") or ""):
                m["description"] = c["description"]
            if notes and notes.lower() not in (m.get("chapter_notes") or "").lower():
                m["chapter_notes"] = f"{m.get('chapter_notes', '')} {notes}".strip()
            if not m.get("topic"):
                m["topic"], m["extra_topic"] = topic, extra
            for p in c.get("prerequisites", []):
                if p not in m["prerequisites"]:
                    m["prerequisites"].append(p)
            m["relations"] = list(m.get("relations") or []) + list(c.get("relations") or [])
    out = list(merged.values())
    # A concept with no topic at all falls back to an OUTLINE topic (never to an extra one).
    fallback = next((c["topic"] for c in out if c.get("topic") and not c.get("extra_topic")), None) \
        or (topics[0] if topics else None)
    for c in out:
        c["topic"] = c.get("topic") or fallback
        c["chapter_notes"] = (c.get("chapter_notes") or "")[:MAX_NOTES_CHARS]
    return out


CONSOLIDATE_PROMPT = """You are tidying the structure of ONE chapter of the course "{course_name}".

Chapter {number}: {title}
Outline topics (copy EXACTLY when a concept fits one):
{topics}

These concepts were found in the book but not placed under an outline topic. Each shows a rough proposed topic:
{items}

Give EVERY concept exactly ONE parent topic:
  - an outline topic above when the concept reasonably belongs there (PREFER this; outline topics may be broad), or
  - a NEW topic with a short Title Case name. Create as FEW new topics as possible: each must hold at least 3
    concepts, and related concepts must share the SAME new topic name (for example all file-handling concepts
    under one topic, not one topic per concept).
Respond ONLY with JSON: {{"assignments": [{{"concept": "...", "topic": "..."}}]}}"""

MIN_NEW_TOPIC_SIZE = 2   # a new topic holding fewer concepts than this is folded into a neighbour


def _group_similar_topic_names(concepts: List[Dict[str, Any]]) -> None:
    """Deterministic part: one extra topic proposed under slightly different names (case, plurals, a word more)
    becomes ONE topic. Changes the concepts in place."""
    canon: List[str] = []
    for c in concepts:
        name = c.get("topic") or ""
        match = difflib.get_close_matches(_dedup_key(name), [_dedup_key(x) for x in canon], n=1, cutoff=0.8)
        if match:
            c["topic"] = next(x for x in canon if _dedup_key(x) == match[0])
        else:
            canon.append(name)


def consolidate_extra_topics(concepts: List[Dict[str, Any]], outline_topics: List[str], chapter: Dict[str, Any],
                             course_name: str, llm: Callable[[str, str], Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Gives every concept ONE parent topic and keeps the number of 'topics not in your outline' small.

    Without this each chunk named its own new topic, so a chapter ended up with dozens of one-concept topics (and the
    same concept under two of them). Steps: (1) same-ish extra topic names become one; (2) ONE small AI call per
    chapter files the leftover concepts under an outline topic where they fit, otherwise under a few shared new
    topics; (3) a new topic still holding a single concept is folded into the closest other topic. Never raises:
    if the AI call fails, step 1's grouping stands. Runs on every concept generation."""
    extras = [c for c in concepts if c.get("extra_topic")]
    if not extras:
        return concepts
    _group_similar_topic_names(extras)
    assigned: Dict[str, str] = {}
    try:
        items = "\n".join(f"- {c['name']}  (proposed: {c['topic']})" for c in extras)
        system = CONSOLIDATE_PROMPT.format(
            course_name=course_name, number=chapter.get("number"), title=chapter.get("title"),
            topics="\n".join(f"- {t}" for t in outline_topics), items=items)
        raw = llm(system, "Assign every concept to one parent topic.")
        for a in (raw or {}).get("assignments") or []:
            name, topic = _clean_topic_name(a.get("concept", "")), _clean_topic_name(a.get("topic", ""))
            if name and topic:
                assigned[_dedup_key(name)] = topic
    except Exception as e:  # noqa: BLE001 - tidying is an improvement, never a reason to lose the run
        logger.warning("Topic consolidation skipped for chapter %s: %s", chapter.get("number"), e)
    for c in extras:
        topic = assigned.get(_dedup_key(c["name"]))
        if not topic:
            continue
        outline = _match_topic(topic, outline_topics)
        if outline:
            c["topic"], c["extra_topic"] = outline, False
        else:
            c["topic"] = topic
    _group_similar_topic_names([c for c in extras if c.get("extra_topic")])
    # fold single-concept new topics into the closest remaining topic (new first, then outline)
    sizes: Dict[str, int] = {}
    for c in extras:
        if c.get("extra_topic"):
            sizes[c["topic"]] = sizes.get(c["topic"], 0) + 1
    for c in extras:
        if not c.get("extra_topic") or sizes.get(c["topic"], 0) >= MIN_NEW_TOPIC_SIZE:
            continue
        others = [t for t, n in sizes.items() if t != c["topic"] and n >= MIN_NEW_TOPIC_SIZE]
        words = set(_dedup_key(f"{c['topic']} {c['name']}").split())
        shared = sorted(others, key=lambda t: -len(words & set(_dedup_key(t).split())))
        near = difflib.get_close_matches(_dedup_key(c["topic"]), [_dedup_key(t) for t in others], n=1, cutoff=0.5)
        if shared and words & set(_dedup_key(shared[0]).split()):
            c["topic"] = shared[0]            # a topic sharing a key word (File Types -> File Handling)
        elif near:
            c["topic"] = next(t for t in others if _dedup_key(t) == near[0])
        else:
            outline = _match_topic(c["topic"], outline_topics) or _match_topic(c["name"], outline_topics)
            if outline:
                c["topic"], c["extra_topic"] = outline, False
    return concepts


# A run is hundreds of AI calls over hours; if it dies late, the finished calls are reused on the next try.
# Keyed on the exact prompt + chunk text, so any change to either misses the cache. Lives in the OS temp dir.
_CACHE_DIR = os.path.join(tempfile.gettempdir(), "conceptintel_extraction_cache")


def _cache_path(system: str, chunk_text: str) -> str:
    key = hashlib.sha256((system + "\x00" + chunk_text).encode("utf-8")).hexdigest()
    return os.path.join(_CACHE_DIR, key + ".json")


def _cache_read(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and isinstance(data.get("concepts"), list) else None
    except (OSError, ValueError):
        return None


def _cache_write(path: str, data: Dict[str, Any]) -> None:
    try:
        os.makedirs(_CACHE_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError:
        pass


def _text(value: Any, limit: int) -> str:
    """Models sometimes return a list where a string was asked for (e.g. several learning outcomes)."""
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v).strip() for v in value if str(v).strip())
    return str(value or "")[:limit]


def _score(value: Any) -> int:
    try:
        return max(1, min(10, int(float(value))))
    except (TypeError, ValueError):
        return 5


MAX_EVIDENCE_CHARS = 450
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n{2,}")
_WORD = re.compile(r"[a-z0-9_+#]{3,}")


def find_evidence(chunk_text: str, name: str, notes: str = "", description: str = "") -> str:
    """The passage of `chunk_text` a concept was drawn from, copied verbatim (no AI, no cost).

    First choice: the sentence that mentions the concept's name, plus the one after it. Otherwise the
    two-sentence window sharing the most words with the model's notes/description - only if it shares enough
    to be a real match. Returns "" rather than a doubtful passage: no evidence beats made-up evidence."""
    sentences = [s.strip() for s in _SENTENCE_SPLIT.split(chunk_text or "") if s and s.strip()]
    if not sentences:
        return ""
    needle = " ".join((name or "").lower().split())
    best = -1
    if needle:
        for i, s in enumerate(sentences):
            if needle in " ".join(s.lower().split()):
                best = i
                break
    if best < 0:
        wanted = set(_WORD.findall(f"{notes} {description}".lower())) - set(_WORD.findall("the and for with that this from are was has have which can will".lower()))
        if len(wanted) >= 4:
            top, top_score = -1, 0
            for i in range(len(sentences)):
                window = " ".join(sentences[i:i + 2]).lower()
                score = len(wanted & set(_WORD.findall(window)))
                if score > top_score:
                    top, top_score = i, score
            if top >= 0 and top_score >= max(4, int(len(wanted) * 0.4)):
                best = top
    if best < 0:
        return ""
    passage = " ".join(sentences[best:best + 2])
    return passage[:MAX_EVIDENCE_CHARS].rstrip()


@trace_ai_call("chapter-concept-extraction")
def extract_chapter_concepts(
    chapter: Dict[str, Any], text: str, course_name: str, existing_names: List[str],
    llm: Callable[[str, str], Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Concepts taught in one chapter's text, each assigned to one of the chapter's topics.
    `chapter` = {number, title, topics: [str]}. Names found in earlier chunks are fed to
    later chunks so one concept keeps one name across the chapter."""
    llm = llm or (lambda system, user: call_json(system, user, max_tokens=8000))
    topics: List[str] = list(chapter.get("topics") or []) or [chapter["title"]]
    known = list(existing_names)
    chunk_results = []
    for chunk in chunk_document(text, target_tokens=EXTRACT_CHUNK_TOKENS, min_tokens=EXTRACT_MIN_CHUNK_TOKENS):
        existing_block = ""
        if known:
            names = "\n".join(f"- {n}" for n in known[:150])
            existing_block = (
                "\nConcepts that already exist in this course's graph. If this text teaches one of them, "
                "return it under EXACTLY that name (the system links it to the existing concept; do not "
                f"rename or re-describe it from scratch):\n{names}\n"
            )
        system = EXTRACT_PROMPT.format(
            course_name=course_name, number=chapter["number"], title=chapter["title"],
            topics="\n".join(f"- {t}" for t in topics), existing_block=existing_block,
        )
        cache_file = _cache_path(system, chunk.text)
        cleaned = _cache_read(cache_file)
        if cleaned is None:
            raw = llm(system, f"Chapter text:\n\n{chunk.text}")
            cleaned = _sanitize_extraction(raw if isinstance(raw, dict) else {})
            _cache_write(cache_file, cleaned)
        # Source passages are found locally (not cached, not an AI call), so old cached extractions get them too.
        cleaned = dict(cleaned, concepts=[
            dict(c, evidence=find_evidence(chunk.text, c["name"], c.get("chapter_notes") or "", c.get("description") or ""),
                 evidence_section=(chunk.section_heading or "")[:120])
            for c in cleaned["concepts"]
        ])
        chunk_results.append(cleaned)
        for c in cleaned["concepts"]:
            if c["name"] not in known:
                known.append(c["name"])
    merged = _merge_chunk_results(chunk_results, topics)
    return consolidate_extra_topics(merged, topics, chapter, course_name, llm)


# ── step 2/3: linking + contexts ─────────────────────────────────────────────

def _default_embed(texts: List[str]) -> List[List[float]]:
    from app.rag.embeddings import embed_texts
    return embed_texts(texts)


def _default_judge(a: linking.Entry, b: linking.Entry) -> bool:
    data = call_json(JUDGE_PROMPT, f"A: {a.text()}\nB: {b.text()}", max_tokens=100)
    return bool(data.get("same")) if isinstance(data, dict) else False


def _default_delta(items: List[Dict[str, str]]) -> Dict[int, str]:
    """items: [{id, concept, known, chapter_notes}] -> {id: new_info ('' = nothing new)}."""
    user = "\n\n".join(
        f"id={i['id']}\nConcept: {i['concept']}\nALREADY KNOWN: {i['known'] or '(only the name is known)'}\n"
        f"NEW CHAPTER SAYS: {i['chapter_notes']}"
        for i in items
    )
    data = call_json(DELTA_PROMPT, user, max_tokens=3000)
    out: Dict[int, str] = {}
    for r in (data.get("results") or []) if isinstance(data, dict) else []:
        if isinstance(r, dict) and isinstance(r.get("id"), int):
            out[r["id"]] = (r.get("new_info") or "").strip()
    return out


def _known_text(description: str, contexts: List[str]) -> str:
    return " ".join(p for p in [description.strip(), *[c.strip() for c in contexts]] if p)


_SYMMETRIC_RELATIONS = {"CONTRASTS_WITH", "RELATED_TO"}
MAX_RELATIONS_PER_CONCEPT = 4


def _resolve_relations(
    chapter_candidates: Dict[int, List[Dict[str, Any]]],
    name_mapping: Dict[str, str],
    known_names: Dict[str, str],
    new_items: Dict[str, Any],
) -> List[ConceptRelationItem]:
    """Typed concept-to-concept links the model proposed, resolved to canonical concept names.

    A relation is kept only when its type is allowed, both ends resolve to a real concept, it is not a
    self-link, and it does not just repeat a prerequisite. Symmetric types are stored once (ordered by
    name) so A<->B and B<->A are one edge; each concept keeps at most MAX_RELATIONS_PER_CONCEPT so a chatty
    model cannot turn the graph into a hairball."""
    prereq_pairs = {(p, name) for name, item in new_items.items() for p in item.prerequisites}
    seen: set = set()
    per_source: Dict[str, int] = {}
    out: List[ConceptRelationItem] = []
    for number in sorted(chapter_candidates):
        for cand in chapter_candidates[number]:
            src = name_mapping.get(normalize_concept_name(cand.get("name", ""))) or name_mapping.get(cand.get("name", ""))
            if not src:
                continue
            for rel in cand.get("relations") or []:
                if not isinstance(rel, dict):
                    continue
                rtype = str(rel.get("type") or "").strip().upper().replace(" ", "_")
                raw_target = rel.get("target")
                if rtype not in RELATION_TYPES or not isinstance(raw_target, str):
                    continue
                tgt = name_mapping.get(raw_target) or known_names.get(_dedup_key(raw_target))
                if not tgt or tgt == src or per_source.get(src, 0) >= MAX_RELATIONS_PER_CONCEPT:
                    continue
                if (src, tgt) in prereq_pairs or (tgt, src) in prereq_pairs:
                    continue
                a, b = (sorted([src, tgt], key=str.lower) if rtype in _SYMMETRIC_RELATIONS else (src, tgt))
                if (a, b, rtype) in seen:
                    continue
                seen.add((a, b, rtype))
                per_source[src] = per_source.get(src, 0) + 1
                out.append(ConceptRelationItem(source=a, target=b, type=rtype))
    return out


MAX_PREREQUISITES = 4

PREREQ_REVIEW_PROMPT = """You are a strict curriculum reviewer for the course "{course}". Below are proposed prerequisite
links. For each one decide: is "needs" a HARD prerequisite of "concept" - a learner genuinely cannot understand
"concept" without first understanding "needs"?

Answer false when the two are only related, usually appear together, share a chapter, one is merely a convenient
lead-in, or the link is really about a different thing (for example: a menu can be built with if/else, so it does
not need the switch statement; identifiers and keywords are neighbouring syntax topics, not dependencies; an
infinite loop is a property of any loop, not of one loop kind). Answer true only for a real dependency
(for example: nested loops need loops; recursion needs functions; variable initialization needs variables).

Respond ONLY with JSON: {{"results": [{{"id": 0, "needs": true}}]}} with one entry for EVERY id."""

REVIEW_BATCH = 40
REVIEW_MAX_DEMOTE_SHARE = 0.6   # a batch where nearly everything "fails" means a bad answer, not bad links


def _default_check_prereqs(items: List[Dict[str, str]], course: str = "") -> Dict[int, bool]:
    """items: [{id, concept, concept_desc, needs, needs_desc}] -> {id: is_hard_prerequisite}."""
    user = "\n\n".join(
        f"id={i['id']}\nconcept: {i['concept']} ({i['concept_desc']})\nneeds: {i['needs']} ({i['needs_desc']})"
        for i in items)
    data = call_json(PREREQ_REVIEW_PROMPT.format(course=course or "this course"), user, max_tokens=3000)
    out: Dict[int, bool] = {}
    for r in (data.get("results") or []) if isinstance(data, dict) else []:
        if isinstance(r, dict) and isinstance(r.get("id"), int) and isinstance(r.get("needs"), bool):
            out[r["id"]] = r["needs"]
    return out


def review_prerequisites(new_items: Dict[str, ConceptDiffItem],
                         check: Callable[[List[Dict[str, str]]], Dict[int, bool]]) -> List[tuple]:
    """Asks the model, in batches, whether each proposed prerequisite is a HARD dependency, and removes the ones that
    are not. Returns the removed (concept, prerequisite) pairs so the caller can keep them as plain 'related' links.

    Never loses links by accident: a failed call, a missing answer, or a batch where nearly everything is rejected
    (a sign of a bad answer) keeps the links as they were."""
    edges = [(c, p) for c, item in new_items.items() for p in item.prerequisites]
    demoted: List[tuple] = []
    for start in range(0, len(edges), REVIEW_BATCH):
        batch = edges[start:start + REVIEW_BATCH]
        items = [{"id": i, "concept": c, "concept_desc": _text(new_items[c].description, 160),
                  "needs": p, "needs_desc": _text(new_items[p].description, 160) if p in new_items else ""}
                 for i, (c, p) in enumerate(batch)]
        try:
            verdicts = check(items)
        except Exception as e:  # noqa: BLE001 - the review is an improvement, never a reason to lose the run
            logger.warning("Prerequisite review skipped for a batch of %d links: %s", len(batch), e)
            continue
        rejected = [batch[i] for i, ok in (verdicts or {}).items() if ok is False and 0 <= i < len(batch)]
        if len(rejected) > REVIEW_MAX_DEMOTE_SHARE * len(batch):
            logger.warning("Prerequisite review rejected %d of %d links in one batch; keeping them", len(rejected), len(batch))
            continue
        demoted.extend(rejected)
    for c, p in demoted:
        if p in new_items[c].prerequisites:
            new_items[c].prerequisites.remove(p)
    return demoted


REFINE_PROMPT = """You are a strict teacher of the course "{course}" checking a concept graph.
You get the list of ALL concept names, then a batch of concepts with their current prerequisites. For every concept
in the batch return:
- "needs": names (from the list, at most 3) a learner MUST understand first. Only real dependencies, in learning
  order. Add one when it is clearly required (a do-while loop needs the while loop; nested if statements need the
  if/else statement; the if statement needs relational operators). Leave it empty for a starting concept.
- "kind_of": the broader concept this is a kind or example of, or null (C++ is a kind of Programming Language; a
  text file is a kind of data file).
- "part_of": the larger whole this is a component of, or null (Input Devices are part of Computer Hardware).
- "applied_in": ONE other concept where this one is mainly used or applied, or null (Arrays are applied in Sorting).
  Only when the use is clear and it is not already a prerequisite either way.
Kind-of and part-of describe what a concept IS; "needs" describes what must be learned first. They can overlap on
purpose: when a learner should meet the overview before its pieces, list the whole/broader concept in BOTH (Computer
Hardware is needed before the CPU and Main Memory, and they are part of it; Computer Programming before Programming
Language; Programming Language before C++). Do not list it in "needs" when the piece can be learned on its own.
Teaching order: a general idea comes before its specific forms (Iteration before the while loop); something is
defined with its data type, so data types come before a variable definition; a technique that works on a thing
needs that thing first (reading a file needs opening the file).
Never name the concept itself, never use a name that is not in the list, and never ask for something that itself
depends on this concept.

Respond ONLY with JSON: {{"results": [{{"concept": "name", "needs": [], "kind_of": null, "part_of": null, "applied_in": null}}]}}
with one entry for EVERY concept in the batch."""

REFINE_BATCH = 30


def _default_refine(names: List[str], batch: List[Dict[str, Any]], course: str = "") -> List[Dict[str, Any]]:
    """batch: [{name, desc, needs}] -> [{concept, needs, kind_of, part_of}] as the model answered them."""
    user = "ALL CONCEPT NAMES:\n" + "; ".join(names) + "\n\nBATCH:\n" + "\n".join(
        f"- {b['name']} ({b['desc']}) | current prerequisites: {b['needs'] or 'none'}" for b in batch)
    data = call_json(REFINE_PROMPT.format(course=course or "this course"), user, max_tokens=4000)
    rows = data.get("results") if isinstance(data, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def refine_graph(new_items: Dict[str, ConceptDiffItem], chapter_of: Dict[str, int],
                 refine: Callable[[List[str], List[Dict[str, Any]]], List[Dict[str, Any]]]):
    """A second, stricter teacher pass over the whole graph. It can ADD a missing prerequisite, REMOVE a wrong one and
    reclassify a link as "kind of" / "part of". Returns (relations to add, changes) where relations are
    ConceptRelationItem objects (PART_OF / EXAMPLE_OF) and changes is {"added": n, "removed": n}.

    Safe by construction: a failed call or a suspicious batch (too few answers, or most links stripped) changes
    nothing, names that are not concepts are ignored, and the result is passed through clean_prerequisites again so
    order, loops, redundancy and the cap still hold. Prerequisites that point at concepts already in the catalog
    graph are never touched."""
    by_lower = {n.lower(): n for n in new_items}
    names = list(new_items)
    relations: List[ConceptRelationItem] = []
    before = {n: list(i.prerequisites) for n, i in new_items.items()}
    for start in range(0, len(names), REFINE_BATCH):
        batch_names = names[start:start + REFINE_BATCH]
        batch = [{"name": n, "desc": _text(new_items[n].description, 120),
                  "needs": [p for p in new_items[n].prerequisites if p in new_items]} for n in batch_names]
        try:
            rows = refine(names, batch)
        except Exception as e:  # noqa: BLE001 - an improvement pass, never a reason to lose the run
            logger.warning("Graph refinement skipped for a batch of %d concepts: %s", len(batch), e)
            continue
        answers: Dict[str, Dict[str, Any]] = {}
        for r in rows or []:
            c = by_lower.get(str(r.get("concept", "")).strip().lower())
            if c in batch_names:
                answers[c] = r
        if len(answers) < 0.7 * len(batch):
            logger.warning("Graph refinement got answers for %d of %d concepts; keeping the batch", len(answers), len(batch))
            continue
        old_links = sum(len(b["needs"]) for b in batch)
        new_links = 0
        proposed: Dict[str, List[str]] = {}
        for c, r in answers.items():
            needs = []
            for raw in (r.get("needs") or [])[:3]:
                p = by_lower.get(str(raw).strip().lower())
                if p and p != c and p not in needs:
                    needs.append(p)
            proposed[c] = needs
            new_links += len(needs)
        if old_links >= 10 and new_links < 0.4 * old_links:
            logger.warning("Graph refinement would strip %d of %d links in one batch; keeping them", old_links - new_links, old_links)
            continue
        for c, r in answers.items():
            external = [p for p in new_items[c].prerequisites if p not in new_items]
            for key, rel_type in (("kind_of", "EXAMPLE_OF"), ("part_of", "PART_OF"), ("applied_in", "APPLIED_IN")):
                parent = by_lower.get(str(r.get(key) or "").strip().lower())
                if parent and parent != c:
                    relations.append(ConceptRelationItem(source=c, target=parent, type=rel_type))
            new_items[c].prerequisites = proposed[c] + external
    clean_prerequisites(new_items, chapter_of)
    added = sum(len(set(i.prerequisites) - set(before[n])) for n, i in new_items.items())
    removed = sum(len(set(before[n]) - set(i.prerequisites)) for n, i in new_items.items())
    return relations, {"added": added, "removed": removed}


_NON_CONCEPT = re.compile(r"^(case study\b|common .*errors?$|chapter summary|review questions?|key terms?\b)", re.I)


def _stem(word: str) -> str:
    return word.lower().rstrip("s")


def drop_non_concepts(new_items: Dict[str, ConceptDiffItem], links: List[Any],
                      contexts: Dict[tuple, Any]) -> List[str]:
    """Deterministic clean-up of things a teacher would never accept as concepts: chapter-summary headings
    ("Case Study: ...", "Common Program Errors") and a combined name that only repeats two concepts that already exist
    separately ("Break and Continue Statements" next to "Break Statement" and "Continue Statement").
    Removes them from the concepts, topic links, chapter contexts and everyone's prerequisites. Returns the names."""
    names = list(new_items)
    drop = [n for n in names if _NON_CONCEPT.search(n.strip())]
    for n in names:
        parts = re.split(r"\s+and\s+", n, maxsplit=1, flags=re.I)
        words = n.split()
        if len(parts) != 2 or len(words) < 3 or n in drop:
            continue
        suffix = _stem(words[-1])
        first = parts[0].strip().lower()
        second = re.sub(r"\s+\w+$", "", parts[1].strip()).lower() if len(parts[1].split()) > 1 else parts[1].strip().lower()
        others = [o for o in names if o != n and o not in drop and _stem(o.split()[-1]) == suffix]
        if any(o.lower().startswith(first) for o in others) and any(o.lower().startswith(second) for o in others):
            drop.append(n)
    if not drop:
        return []
    gone = set(drop)
    for n in gone:
        new_items.pop(n, None)
    for item in new_items.values():
        item.prerequisites = [p for p in item.prerequisites if p not in gone]
    links[:] = [lk for lk in links if lk.concept_name not in gone]
    for key in [k for k in contexts if k[0] in gone]:
        del contexts[key]
    logger.info("Dropped %d non-concept(s): %s", len(gone), sorted(gone))
    return sorted(gone)


GROUP_PROMPT = """You are a strict teacher of the course "{course}" tidying a concept graph.
Below are concepts (name, chapter, short description, and the broader concept it already belongs to, if any).
Find groups of 2 to 8 concepts that are kinds of, or parts of, ONE broader idea that is NOT in the list yet, for
example Integer, Floating-Point, char and bool are kinds of "Data Types"; if, switch and the conditional operator are
forms of "Decision Making". For each group return:
- "name": the broader idea (short, title case, not already a name in the list, not one of its members),
- "description": one or two sentences defining it for a beginner,
- "relation": "kind_of" when members are kinds of it, "part_of" when they are components of it,
- "members": exact names from the list.
Only propose a group when the broader idea is a real concept a teacher would name; skip loose collections. Skip
members that already belong to a broader concept in the list. Return at most 12 groups.

Respond ONLY with JSON: {{"groups": [{{"name": "", "description": "", "relation": "kind_of", "members": []}}]}}"""

GROUP_BATCH = 120
MAX_GROUPS = 15


def _default_group(items: List[Dict[str, Any]], course: str = "") -> List[Dict[str, Any]]:
    """items: [{name, chapter, desc, parent}] -> groups as the model proposed them (may be empty)."""
    out: List[Dict[str, Any]] = []
    for start in range(0, len(items), GROUP_BATCH):
        chunk = items[start:start + GROUP_BATCH]
        user = "\n".join(
            f"- {i['name']} (ch {i['chapter']}): {i['desc']}" + (f" [already part/kind of {i['parent']}]" if i.get("parent") else "")
            for i in chunk)
        data = call_json(GROUP_PROMPT.format(course=course or "this course"), user, max_tokens=3000)
        rows = data.get("groups") if isinstance(data, dict) else None
        out += [g for g in rows if isinstance(g, dict)] if isinstance(rows, list) else []
    return out


def add_overviews(new_items: Dict[str, ConceptDiffItem], links: List[Any], contexts: Dict[tuple, Any],
                  relations: List[ConceptRelationItem],
                  propose: Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]) -> List[str]:
    """Adds a broader 'overview' concept for groups of sibling concepts that have none (Data Types above Integer,
    Floating-Point, char, bool). Every member then needs the overview first and is marked as a kind/part of it. The
    overview sits in the earliest chapter and topic of its members and needs nothing itself, so it can never create a
    loop. Never raises; a bad or empty answer adds nothing. Returns the names added."""
    first: Dict[str, int] = {}
    topic_of: Dict[tuple, str] = {}
    for lk in links:
        first[lk.concept_name] = min(lk.chapter_number, first.get(lk.concept_name, lk.chapter_number))
        topic_of.setdefault((lk.concept_name, lk.chapter_number), lk.topic_name)
    parent_of = {r.source: r.target for r in relations if r.type in ("PART_OF", "EXAMPLE_OF")}
    payload = [{"name": n, "chapter": first.get(n, 0), "desc": _text(i.description, 90), "parent": parent_of.get(n, "")}
               for n, i in new_items.items()]
    try:
        groups = propose(payload) or []
    except Exception as e:  # noqa: BLE001 - an improvement pass, never a reason to lose the run
        logger.warning("Overview grouping skipped: %s", e)
        return []
    by_lower = {n.lower(): n for n in new_items}
    taken = {_dedup_key(n) for n in new_items}
    added: List[str] = []
    for g in groups[:MAX_GROUPS]:
        name = _text(g.get("name"), 80).strip()
        desc = _text(g.get("description"), 400).strip()
        members = []
        for raw in g.get("members") or []:
            m = by_lower.get(str(raw).strip().lower())
            if m and m not in members and m not in added and m.lower() != name.lower():
                members.append(m)
        if not name or not desc or _dedup_key(name) in taken or not 2 <= len(members) <= 8:
            continue
        rel_type = "PART_OF" if str(g.get("relation")) == "part_of" else "EXAMPLE_OF"
        chapter = min(first.get(m, 0) for m in members)
        if chapter <= 0:
            continue
        topic = next((topic_of[(m, chapter)] for m in members if (m, chapter) in topic_of), None)
        if topic is None:
            continue
        outcome = f"After studying this, students will be able to explain {name} and tell its parts apart."
        new_items[name] = ConceptDiffItem(name=name, description=desc, difficulty="Easy", importance_score=6, depth="Core",
                                          learning_outcomes=outcome, prerequisites=[], is_new=True)
        taken.add(_dedup_key(name))
        added.append(name)
        links.append(TopicConceptLink(chapter_number=chapter, topic_name=topic, concept_name=name))
        contexts[(name, chapter)] = ChapterContextItem(concept_name=name, chapter_number=chapter, summary=desc,
                                                       learning_outcomes=outcome)
        for m in members:
            if name not in new_items[m].prerequisites:
                new_items[m].prerequisites.append(name)
            relations[:] = [r for r in relations if not ({r.source, r.target} == {m, name})]
            relations.append(ConceptRelationItem(source=m, target=name, type=rel_type))
    if added:
        logger.info("Added %d overview concept(s): %s", len(added), added)
    return added


_DEPTH_INTRO = re.compile(r"\b(intro(duction)?|overview|brief(ly)?|basics?|basic|awareness|survey|orientation|history)\b", re.I)
_DEPTH_DETAILED = re.compile(r"\b(advanced|in[- ]depth|detailed|deep dive|mastery|comprehensive)\b", re.I)


def depth_from_topic(topic: str) -> str:
    """How deeply the course goes, read from the outline's own wording for the topic: "Introduction to ...",
    "Overview of ..." -> Intro; "Advanced ...", "In-depth ..." -> Detailed; anything else -> Core. The teacher can
    change it per concept in the review window."""
    t = topic or ""
    if _DEPTH_DETAILED.search(t):
        return "Detailed"
    if _DEPTH_INTRO.search(t):
        return "Intro"
    return "Core"


NOTE_PROMPT = """You are a strict teacher of the course "{course}". For each proposed prerequisite link decide how well
"needs" is a real, hard prerequisite of "concept", and say why in ONE short sentence that starts with "Needed because".
Give "confidence" from 0 to 1: 0.9+ means a learner clearly cannot follow "concept" without "needs"; 0.5 means it is
a helpful lead-in but arguable; below 0.4 means you doubt it. Be honest: a doubtful link must get a low number.

Respond ONLY with JSON: {{"results": [{{"id": 0, "reason": "Needed because ...", "confidence": 0.8}}]}} with one entry for every id."""

NOTE_BATCH = 40
REVIEW_BELOW = 0.6


def _default_annotate(items: List[Dict[str, str]], course: str = "") -> Dict[int, Dict[str, Any]]:
    """items: [{id, concept, concept_desc, needs, needs_desc}] -> {id: {reason, confidence}}."""
    user = "\n\n".join(
        f"id={i['id']}\nconcept: {i['concept']} ({i['concept_desc']})\nneeds: {i['needs']} ({i['needs_desc']})" for i in items)
    data = call_json(NOTE_PROMPT.format(course=course or "this course"), user, max_tokens=4000)
    out: Dict[int, Dict[str, Any]] = {}
    for r in (data.get("results") or []) if isinstance(data, dict) else []:
        if isinstance(r, dict) and isinstance(r.get("id"), int):
            out[r["id"]] = r
    return out


def annotate_prerequisites(new_items: Dict[str, ConceptDiffItem], contexts: Dict[tuple, Any], links: List[Any],
                           annotate: Callable[[List[Dict[str, str]]], Dict[int, Dict[str, Any]]]) -> List[PrerequisiteNote]:
    """One note per prerequisite link: why it exists, how sure the reviewer is (0-1) and the book section the
    dependent concept was taken from. Nothing is invented: when the model gives no answer, or an unusable one, the
    reason and confidence stay empty and the link is flagged for the teacher; the book section is only ever copied
    from the extraction's own evidence, otherwise left empty. Links with confidence below REVIEW_BELOW are flagged.
    Never raises. Links to concepts that are not part of this run (already in the graph) get no note."""
    first: Dict[str, int] = {}
    for lk in links:
        first[lk.concept_name] = min(lk.chapter_number, first.get(lk.concept_name, lk.chapter_number))

    def section(concept: str) -> str:
        ctx = contexts.get((concept, first.get(concept, 0)))
        if not ctx or not getattr(ctx, "evidence", ""):
            return ""  # no book passage behind the concept, so no reference
        return _text(getattr(ctx, "evidence_section", ""), 120) or f"Chapter {first[concept]}"

    edges = [(c, p) for c, item in new_items.items() for p in item.prerequisites if p in new_items]
    notes: List[PrerequisiteNote] = []
    for start in range(0, len(edges), NOTE_BATCH):
        batch = edges[start:start + NOTE_BATCH]
        items = [{"id": i, "concept": c, "concept_desc": _text(new_items[c].description, 140),
                  "needs": p, "needs_desc": _text(new_items[p].description, 140)} for i, (c, p) in enumerate(batch)]
        try:
            answers = annotate(items) or {}
        except Exception as e:  # noqa: BLE001 - an annotation is never a reason to lose the run
            logger.warning("Prerequisite notes skipped for a batch of %d links: %s", len(batch), e)
            answers = {}
        for i, (c, p) in enumerate(batch):
            a = answers.get(i) or {}
            reason = _text(a.get("reason"), 220).strip()
            try:
                conf = max(0.0, min(1.0, float(a.get("confidence"))))
            except (TypeError, ValueError):
                conf = None
            if not reason or conf is None:
                reason, conf = "", None
            notes.append(PrerequisiteNote(concept=c, prerequisite=p, reason=reason, confidence=conf, source=section(c),
                                          review=conf is None or conf < REVIEW_BELOW))
    return notes


def lint_graph(new_items: Dict[str, ConceptDiffItem], relations: List[ConceptRelationItem]) -> List[str]:
    """Final automatic check of the finished diff. It only reports (the findings are logged for the run), because every
    real fix needs judgement; it catches the mistakes found when teachers audited generated graphs by hand:
    a prerequisite loop, a link pointing at a concept that does not exist, two concepts that are each other's part or
    kind, a concept that is a kind/part of something and also a prerequisite OF that same thing, a concept with more
    than the cap of prerequisites, and a concept left with no link of any kind."""
    problems: List[str] = []
    names = set(new_items)
    for c, item in new_items.items():
        for p in item.prerequisites:
            if p == c:
                problems.append(f"'{c}' needs itself")
        if len(item.prerequisites) > MAX_PREREQUISITES:
            problems.append(f"'{c}' has {len(item.prerequisites)} prerequisites (cap {MAX_PREREQUISITES})")
    kept = {c: [p for p in i.prerequisites if p in names] for c, i in new_items.items()}
    for c in names:  # loop check: can a prerequisite of c reach c again
        for p in kept[c]:
            if _path_exists(kept, c, p):
                problems.append(f"prerequisite loop through '{c}' and '{p}'")
    directed = {(r.source, r.target) for r in relations if r.type in ("PART_OF", "EXAMPLE_OF")}
    for a, b in directed:
        if (b, a) in directed:
            problems.append(f"'{a}' and '{b}' are each other's part/kind")
        if b in new_items and a in new_items[b].prerequisites:
            problems.append(f"'{a}' is part/kind of '{b}' but also a prerequisite of it")
    linked = {r.source for r in relations} | {r.target for r in relations}
    for c, item in new_items.items():
        depended = any(c in i.prerequisites for i in new_items.values())
        if not item.prerequisites and not depended and c not in linked:
            problems.append(f"'{c}' has no link of any kind")
    for line in problems:
        logger.warning("Graph check: %s", line)
    return problems


def reconcile_relations(relations: List[ConceptRelationItem], typed: List[ConceptRelationItem],
                        new_items: Dict[str, ConceptDiffItem]) -> List[ConceptRelationItem]:
    """Adds the kind-of / part-of links the refinement found. A typed link replaces any older relation on the same pair.
    It may sit beside a prerequisite on that pair (overview first: Computer Hardware is needed before the CPU AND the
    CPU is part of it), but a plain 'related' / 'contrasts' link never duplicates a prerequisite."""
    prereq_pairs = {frozenset((c, p)) for c, i in new_items.items() for p in i.prerequisites}
    typed_pairs = {frozenset((t.source, t.target)) for t in typed}
    kept = [r for r in relations
            if frozenset((r.source, r.target)) not in typed_pairs and frozenset((r.source, r.target)) not in prereq_pairs]
    seen = set()
    out = list(kept)
    for t in typed:
        key = (t.source, t.target, t.type)
        if key not in seen:
            seen.add(key)
            out.append(t)
    return out


def clean_prerequisites(new_items: Dict[str, ConceptDiffItem], chapter_of: Dict[str, int]) -> int:
    """Makes the prerequisite links a clean, readable partial order. Deterministic, no AI calls.

    1. A concept can only need something taught in the same or an EARLIER chapter.
    2. No loops: a link that would close a loop is dropped.
    3. Transitive reduction: A->B is dropped when A already reaches B through other links, so
       every "what must come first" fact is kept but the redundant shortcuts go.
    4. Soft cap of MAX_PREREQUISITES per concept; only when over it, links from the furthest
       chapter (the weakest) go first.
    Prerequisites that point at concepts already in the graph are left as they are.
    Returns the number of prerequisite links that remain."""
    ch = lambda n: chapter_of.get(n, 0)
    order = {n: i for i, n in enumerate(new_items)}
    kept: Dict[str, List[str]] = {n: [] for n in new_items}          # concept -> its new-concept prerequisites
    external: Dict[str, List[str]] = {n: [] for n in new_items}      # prerequisites that already exist
    edges = []
    for name, item in new_items.items():
        for p in item.prerequisites:
            if p not in new_items:
                external[name].append(p)
            elif ch(p) <= ch(name):
                edges.append((p, name))
    # strongest first: nearest chapter, then original order, so the weakest link is the one a loop drops
    edges.sort(key=lambda e: (ch(e[1]) - ch(e[0]), order[e[0]]))

    for p, c in edges:                      # edge p -> c means "p comes before c"
        if p == c or _path_exists(kept, c, p):   # would close a loop
            continue
        if p not in kept[c]:
            kept[c].append(p)

    for c in new_items:                     # transitive reduction
        for p in list(kept[c]):
            kept[c].remove(p)
            if not _path_exists(kept, p, c):    # no other route p -> c, so the link is needed
                kept[c].append(p)

    total = 0
    for c, item in new_items.items():
        ps = sorted(kept[c], key=lambda p: (ch(c) - ch(p), order[p]))[:MAX_PREREQUISITES]
        item.prerequisites = ps + external[c]
        total += len(item.prerequisites)
    return total


def _path_exists(kept: Dict[str, List[str]], src: str, dst: str) -> bool:
    """True when src comes before dst through the current links (kept[c] = what c needs)."""
    children: Dict[str, List[str]] = {}
    for c, ps in kept.items():
        for p in ps:
            children.setdefault(p, []).append(c)
    stack, seen = [src], {src}
    while stack:
        cur = stack.pop()
        if cur == dst:
            return True
        for nxt in children.get(cur, []):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return False


def build_hierarchy_diff(
    outline: List[Dict[str, Any]],
    chapter_candidates: Dict[int, List[Dict[str, Any]]],
    existing_nodes: List[Dict[str, Any]],
    existing_contexts: List[Dict[str, Any]],
    embed: Optional[linking.EmbedFn] = _default_embed,
    judge: Optional[linking.JudgeFn] = _default_judge,
    delta: Callable[[List[Dict[str, str]]], Dict[int, str]] = _default_delta,
    high_threshold: Optional[float] = None,
    check_prereqs: Optional[Callable[[List[Dict[str, str]]], Dict[int, bool]]] = None,
    refine: Optional[Callable[[List[str], List[Dict[str, Any]]], List[Dict[str, Any]]]] = None,
    group: Optional[Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]] = None,
    annotate: Optional[Callable[[List[Dict[str, str]]], Dict[int, Dict[str, Any]]]] = None,
) -> GraphDiff:
    """Turns per-chapter candidates into a reviewable diff.

    outline:            [{number, title, topics: [str]}] - the FULL approved outline (the
                        diff always carries it, so chapters with no upload still appear
                        as empty skeleton nodes).
    chapter_candidates: {chapter_number: [candidate dicts from extract_chapter_concepts]}
                        - only chapters that have uploaded text are present.
    """
    high = high_threshold if high_threshold is not None else settings.CONCEPT_SEMANTIC_DEDUP_THRESHOLD
    pool = [linking.Entry(n.get("name", ""), n.get("description") or "") for n in existing_nodes]
    desc_by_name = {n.get("name", ""): (n.get("description") or "") for n in existing_nodes}
    contexts_by_concept: Dict[str, List[str]] = {}
    for c in existing_contexts:
        if c.get("summary"):
            contexts_by_concept.setdefault(c["concept_name"], []).append(c["summary"])

    new_items: Dict[str, ConceptDiffItem] = {}
    name_mapping: Dict[str, str] = {}              # raw model name -> canonical name
    links: List[TopicConceptLink] = []
    link_seen = set()
    contexts: Dict[tuple, ChapterContextItem] = {}  # (canonical, chapter_number)
    delta_jobs: List[Dict[str, Any]] = []
    prereq_raw: Dict[str, List[str]] = {}
    matched = 0

    chapter_topics = {c["number"]: (list(c.get("topics") or []) or [c["title"]]) for c in outline}
    extra_topics: Dict[int, List[str]] = {}         # chapter -> topics the book has but the outline lacks

    for chapter in sorted(outline, key=lambda c: c["number"]):
        number = chapter["number"]
        cands = chapter_candidates.get(number)
        if not cands:
            continue
        # unique per chapter by dedup key (extraction already merged, this is a safety net)
        uniq: Dict[str, Dict[str, Any]] = {}
        for c in cands:
            name = normalize_concept_name(c.get("name", ""))
            if name and not _is_never_a_concept(name) and _dedup_key(name) not in uniq:
                uniq[_dedup_key(name)] = dict(c, name=name)
        entries = [linking.Entry(c["name"], c.get("description", "")) for c in uniq.values()]
        mapping = linking.link_candidates(entries, pool, embed, judge, high)

        for cand in uniq.values():
            raw = cand["name"]
            target = mapping.get(raw)
            canonical = target or raw
            name_mapping[raw] = canonical
            topic = cand.get("topic") or chapter_topics[number][0]
            if cand.get("extra_topic") and _dedup_key(topic) not in {_dedup_key(t) for t in chapter_topics[number]} \
                    and topic not in extra_topics.setdefault(number, []):
                extra_topics[number].append(topic)
            notes = (cand.get("chapter_notes") or "").strip()

            if target is None:
                new_items[canonical] = ConceptDiffItem(
                    name=canonical,
                    description=_text(cand.get("description"), 500),
                    difficulty=cand.get("difficulty") or "Medium",
                    importance_score=_score(cand.get("importance_score")),
                    learning_outcomes=_text(cand.get("learning_outcomes"), 300),
                    prerequisites=[],
                    is_new=True,
                    depth=depth_from_topic(topic),
                )
                pool.append(linking.Entry(canonical, cand.get("description", "")))
                desc_by_name[canonical] = cand.get("description") or ""
                prereq_raw[canonical] = list(cand.get("prerequisites") or [])
            else:
                matched += 1

            lk = (number, topic, canonical)
            if lk not in link_seen:
                link_seen.add(lk)
                links.append(TopicConceptLink(chapter_number=number, topic_name=topic, concept_name=canonical))

            if (canonical, number) in contexts:  # same concept under two topics of one chapter
                continue
            if target is None:
                contexts[(canonical, number)] = ChapterContextItem(
                    concept_name=canonical, chapter_number=number,
                    summary=notes or _text(cand.get("description"), 500),
                    learning_outcomes=_text(cand.get("learning_outcomes"), 300),
                    adds_nothing=False, linked_existing=False,
                    evidence=_text(cand.get("evidence"), MAX_EVIDENCE_CHARS),
                    evidence_section=_text(cand.get("evidence_section"), 120),
                )
            else:
                contexts[(canonical, number)] = ChapterContextItem(
                    concept_name=canonical, chapter_number=number, summary="", adds_nothing=True,
                    linked_existing=True,
                    evidence=_text(cand.get("evidence"), MAX_EVIDENCE_CHARS),
                    evidence_section=_text(cand.get("evidence_section"), 120),
                )
                if notes:
                    delta_jobs.append({
                        "key": (canonical, number), "concept": canonical, "chapter_notes": notes,
                        "known": _known_text(desc_by_name.get(canonical, ""), contexts_by_concept.get(canonical, [])),
                    })
        # What this chapter contributed is "known" to later chapters in the same run.
        for (canon, num), ctx in contexts.items():
            if num == number and ctx.summary:
                contexts_by_concept.setdefault(canon, []).append(ctx.summary)

    _apply_deltas(contexts, delta_jobs, delta)

    # prerequisites: only for NEW concepts, resolved to canonical names (existing behaviour)
    known_names = {_dedup_key(e.name): e.name for e in pool}
    relationship_count = 0
    for canonical, raws in prereq_raw.items():
        for p in raws:
            pc = name_mapping.get(p) or known_names.get(_dedup_key(p))
            if pc and pc != canonical and pc not in new_items[canonical].prerequisites:
                new_items[canonical].prerequisites.append(pc)
                relationship_count += 1

    drop_non_concepts(new_items, links, contexts)

    first_chapter: Dict[str, int] = {}
    for lk in links:
        first_chapter[lk.concept_name] = min(lk.chapter_number, first_chapter.get(lk.concept_name, lk.chapter_number))
    relationship_count = clean_prerequisites(new_items, first_chapter)
    demoted = review_prerequisites(new_items, check_prereqs) if check_prereqs else []
    relationship_count -= len(demoted)

    relations = _resolve_relations(chapter_candidates, name_mapping, known_names, new_items)
    # A link that is not a hard prerequisite is still a real connection: keep it as "related", not lost.
    have = {frozenset((r.source, r.target)) for r in relations}
    for c, p in demoted:
        if frozenset((c, p)) not in have:
            have.add(frozenset((c, p)))
            a, b = sorted([c, p], key=str.lower)
            relations.append(ConceptRelationItem(source=a, target=b, type="RELATED_TO"))

    if refine:
        typed, _changes = refine_graph(new_items, first_chapter, refine)
        relationship_count = sum(len(i.prerequisites) for i in new_items.values())
        relations = reconcile_relations(relations, typed, new_items)

    if group:
        if add_overviews(new_items, links, contexts, relations, group):
            for lk in links:
                first_chapter[lk.concept_name] = min(lk.chapter_number, first_chapter.get(lk.concept_name, lk.chapter_number))
            clean_prerequisites(new_items, first_chapter)
            relationship_count = sum(len(i.prerequisites) for i in new_items.values())

    # a dropped concept must not survive as the end of a relation
    valid = set(new_items) | set(known_names.values())
    relations = [r for r in relations if r.source in valid and r.target in valid]
    lint_graph(new_items, relations)
    notes = annotate_prerequisites(new_items, contexts, links, annotate) if annotate else []

    return GraphDiff(
        concepts=list(new_items.values()),
        new_concept_count=len(new_items),
        matched_existing_count=matched,
        new_relationship_count=relationship_count,
        chapters=[
            OutlineChapterItem(
                number=c["number"], title=c["title"],
                topics=[OutlineTopicItem(name=t) for t in chapter_topics[c["number"]]]
                + [OutlineTopicItem(name=t, extra=True) for t in extra_topics.get(c["number"], [])],
            )
            for c in sorted(outline, key=lambda c: c["number"])
        ],
        topic_links=links,
        chapter_contexts=list(contexts.values()),
        relations=relations,
        prerequisite_notes=notes,
    )


def _apply_deltas(
    contexts: Dict[tuple, ChapterContextItem], jobs: List[Dict[str, Any]],
    delta: Callable[[List[Dict[str, str]]], Dict[int, str]],
) -> None:
    """Fills in the chapter context of re-used concepts with only what is new. If the
    model call fails, the chapter's notes are kept whole rather than lost - a verbose
    context is recoverable in review, a missing one is not."""
    for start in range(0, len(jobs), DELTA_BATCH_SIZE):
        batch = jobs[start:start + DELTA_BATCH_SIZE]
        payload = [{"id": i, "concept": j["concept"], "known": j["known"], "chapter_notes": j["chapter_notes"]}
                   for i, j in enumerate(batch)]
        try:
            result = delta(payload)
        except Exception as e:  # noqa: BLE001
            logger.warning("Chapter-context delta failed (%s) - keeping full chapter notes", e)
            result = {i: j["chapter_notes"] for i, j in enumerate(batch)}
        for i, job in enumerate(batch):
            new_info = (result.get(i) or "").strip()[:MAX_NOTES_CHARS]
            ctx = contexts[job["key"]]
            ctx.summary = new_info
            ctx.adds_nothing = not new_info
