"""Read-only quality audit of a catalog's concept graph (nothing is modified).

Checks: junk names, duplicate / near-duplicate concepts, vague one-word names, missing
descriptions, isolated nodes, prerequisite cycles, difficulty inversions (a prerequisite
harder than the concept that depends on it), and writes a CSV of every prerequisite link
so a lecturer can mark each one correct/incorrect. That rated sample is the only honest way
to put a number on graph accuracy - no script can prove it "exactly correct".

Run from backend/:
    python scripts/audit_graph.py --catalog 5
"""
import argparse
import csv
import sys
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.content_processing.generation_service import _is_never_a_concept, normalize_concept_name  # noqa: E402
from app.knowledge_graph.services import neo4j_service  # noqa: E402

RANK = {"easy": 1, "medium": 2, "hard": 3}


def find_cycle(ids, edges):
    adj = {i: [] for i in ids}
    for e in edges:
        adj.setdefault(e["source"], []).append(e["target"])
    state = {}
    def dfs(n, path):
        state[n] = 1
        for m in adj.get(n, []):
            if state.get(m) == 1:
                return path + [n, m]
            if m not in state:
                r = dfs(m, path + [n])
                if r:
                    return r
        state[n] = 2
        return None
    for i in ids:
        if i not in state:
            r = dfs(i, [])
            if r:
                return r
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--catalog", type=int, required=True)
    args = ap.parse_args()

    g = neo4j_service.get_catalog_graph(args.catalog, strict=True)
    nodes, edges = g["nodes"], g["edges"]
    by_id = {n["id"]: n for n in nodes}
    names = {n["id"]: normalize_concept_name(n["name"] or "") for n in nodes}
    print(f"Catalog {args.catalog}: {len(nodes)} concepts, {len(edges)} prerequisite links")

    diff = {}
    for n in nodes:
        diff[n.get("difficulty") or "none"] = diff.get(n.get("difficulty") or "none", 0) + 1
    print("Difficulty:", diff)

    print("\nJunk names:", [names[i] for i in names if _is_never_a_concept(names[i])] or "none")
    print("Vague one-word names:", [names[i] for i in names if len(names[i].split()) == 1] or "none")
    print("No description:", [names[i] for i, n in by_id.items() if not (n.get("description") or "").strip()] or "none")

    linked = {e["source"] for e in edges} | {e["target"] for e in edges}
    print("Isolated (no links):", [names[i] for i in by_id if i not in linked] or "none")

    ids = list(by_id)
    dups = []
    for a in range(len(ids)):
        for b in range(a + 1, len(ids)):
            r = SequenceMatcher(None, names[ids[a]].lower(), names[ids[b]].lower()).ratio()
            if r >= 0.85:
                dups.append((names[ids[a]], names[ids[b]], round(r, 2)))
    print("Near-duplicates:", dups or "none")

    cyc = find_cycle(ids, edges)
    print("Prerequisite cycle:", [names.get(i, i) for i in cyc] if cyc else "none")

    inv = []
    for e in edges:
        s, t = by_id.get(e["source"]), by_id.get(e["target"])
        if s and t and RANK.get((s.get("difficulty") or "").lower(), 0) > RANK.get((t.get("difficulty") or "").lower(), 9):
            inv.append((names[e["source"]], names[e["target"]]))
    print("Difficulty inversions (prerequisite harder than dependent):", inv or "none")

    # Grounding: is each concept actually mentioned in the course's uploaded material?
    try:
        from sqlalchemy import func
        from app.database.connection import SessionLocal
        from app.database.models import ContentChunk, Course
        db = SessionLocal()
        cids = [c.id for c in db.query(Course).filter(Course.catalog_id == args.catalog).all()]
        text = " ".join(t.lower() for (t,) in db.query(ContentChunk.text).filter(ContentChunk.course_id.in_(cids)).all()) if cids else ""
        if text:
            ungrounded = [names[i] for i in names if not any(w in text for w in [names[i].lower()] + [x for x in names[i].lower().split() if len(x) > 6])]
            print(f"Not found in course material ({len(ungrounded)}/{len(names)}):", ungrounded or "none")
        else:
            print("Grounding: no uploaded course material to compare against.")
        db.close()
    except Exception as exc:  # noqa: BLE001
        print("Grounding check skipped:", exc)

    out = Path(__file__).resolve().parent.parent / "benchmarks" / f"graph_rating_sheet_catalog{args.catalog}.csv"
    out.parent.mkdir(exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["prerequisite", "leads_to", "lecturer_correct (Y/N)", "comment"])
        for e in edges:
            w.writerow([names.get(e["source"]), names.get(e["target"]), "", ""])
    print(f"\nRating sheet for lecturers: {out}")


if __name__ == "__main__":
    main()
