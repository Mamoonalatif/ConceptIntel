"""Teacher conveniences over the approved concept hierarchy: a coverage report (what is missing) and a rating
sheet (a CSV the teacher fills in to measure concept quality). Pure functions over the hierarchy structure
returned by `neo4j_service.get_catalog_hierarchy`, so they cost no AI calls and are easy to test."""
import csv
import io
from typing import Any, Callable, Dict, List


def concept_coverage(hierarchy: List[Dict[str, Any]], text_coverage: List[Dict[str, Any]],
                     outline: List[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Per outline chapter: concepts, topics with none, concepts lacking a book passage, and whether the chapter
    has usable uploaded text. The chapter list comes from the APPROVED OUTLINE (so it works before anything is
    generated); the graph `hierarchy` only supplies the concepts found so far. `text_coverage` is
    `service.chapter_coverage` output ({number, ready, ...})."""
    ready = {c["number"]: bool(c.get("ready")) for c in text_coverage}
    in_graph = {ch["number"]: ch for ch in hierarchy}
    base = outline if outline else [{"number": ch["number"], "title": ch["title"],
                                     "topics": [t["name"] for t in ch["topics"] if not t.get("extra")]} for ch in hierarchy]
    chapters = []
    for oc in sorted(base, key=lambda c: c["number"]):
        g_topics = {t["name"]: t for t in (in_graph.get(oc["number"]) or {}).get("topics", [])}
        names = list(oc.get("topics") or [])
        extra = [n for n, t in g_topics.items() if n not in names and t.get("extra")]
        concepts = [c for t in g_topics.values() for c in t["concepts"]]
        empty_topics = [n for n in names if not (g_topics.get(n) or {}).get("concepts")]
        chapters.append({
            "number": oc["number"],
            "title": oc["title"],
            "topic_count": len(names) + len(extra),
            "concept_count": len(concepts),
            "empty_topics": empty_topics,
            "without_evidence": sum(1 for c in concepts if not c.get("evidence")),
            "has_text": ready.get(oc["number"], False),
            # what the teacher should do next for this chapter
            "state": ("no_text" if not ready.get(oc["number"], False) and not concepts
                      else "not_generated" if not concepts
                      else "gaps" if empty_topics
                      else "complete"),
        })
    return {
        "chapters": chapters,
        "totals": {
            "chapters": len(chapters),
            "complete": sum(1 for c in chapters if c["state"] == "complete"),
            "concepts": sum(c["concept_count"] for c in chapters),
            "empty_topics": sum(len(c["empty_topics"]) for c in chapters),
            "without_evidence": sum(c["without_evidence"] for c in chapters),
        },
    }


RATING_COLUMNS = ["Chapter", "Topic", "Concept", "What the chapter says", "From the book",
                  "Rating (correct / wrong / unclear)", "Notes"]


def _safe(cell: Any) -> str:
    """Stops a spreadsheet treating text as a formula (a cell starting with = + - @)."""
    text = " ".join(str(cell or "").split())
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


def rating_sheet_csv(hierarchy: List[Dict[str, Any]]) -> str:
    """One row per concept (in outline order) with empty Rating/Notes columns for the teacher to fill in.
    A leading BOM makes Excel read it as UTF-8."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(RATING_COLUMNS)
    for ch in hierarchy:
        for t in ch["topics"]:
            for c in t["concepts"]:
                writer.writerow([
                    _safe(f"{ch['number']}. {ch['title']}"), _safe(t["name"]), _safe(c["name"]),
                    _safe(c.get("chapter_summary")), _safe(c.get("evidence")), "", "",
                ])
    return "﻿" + buf.getvalue()


GUIDE_MAX_CHARS = 12000

GUIDE_PROMPT = """You compare a university course guide with the concepts in its knowledge graph.
List the TOPICS the guide expects students to learn (short phrases from the guide, no administrative rows such as
credit hours, grading or exams). For each topic decide whether the concept list covers it: "covered" when at least
one concept clearly teaches it (name the concept), otherwise "missing". Be strict; do not mark something covered
just because the words are similar.

Respond ONLY with JSON: {"topics": [{"topic": "...", "status": "covered", "concept": "name or empty"}]}"""


def guide_coverage(guide_text: str, concept_names: List[str],
                   compare: Callable[[str, List[str]], List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Which topics of the uploaded course guide have no concept in the graph. `compare(guide_text, names)` returns
    [{topic, status, concept}] (one AI call in production). A concept the model names must really exist; anything
    else is treated as missing, so a covered claim can never be invented. Returns {covered, missing, checked}."""
    names = {n.lower(): n for n in concept_names}
    covered: List[Dict[str, str]] = []
    missing: List[str] = []
    seen = set()
    for row in compare((guide_text or "")[:GUIDE_MAX_CHARS], concept_names) or []:
        topic = " ".join(str(row.get("topic") or "").split())[:160]
        if not topic or topic.lower() in seen:
            continue
        seen.add(topic.lower())
        concept = names.get(str(row.get("concept") or "").strip().lower())
        if row.get("status") == "covered" and concept:
            covered.append({"topic": topic, "concept": concept})
        else:
            missing.append(topic)
    return {"checked": len(seen), "covered": covered, "missing": missing}
