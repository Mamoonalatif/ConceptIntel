"""Repair a stored concept graph so the audit's mechanical weaknesses are resolved automatically.

  * difficulty inversions: a concept is raised to at least the level of each prerequisite
Removing or merging concepts is a teaching decision, so only difficulty is auto-fixed;
the audit lists anything else for the lecturer.

Dry run by default; pass --apply to write to Neo4j.   python scripts/fix_graph.py --catalog 5 [--apply]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.knowledge_graph.services import neo4j_service  # noqa: E402

RANK = {"easy": 1, "medium": 2, "hard": 3}
NAME = {1: "Easy", 2: "Medium", 3: "Hard"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--catalog", type=int, required=True)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    g = neo4j_service.get_catalog_graph(args.catalog, strict=True)
    nodes = {n["id"]: n for n in g["nodes"]}
    level = {i: RANK.get((n.get("difficulty") or "").lower(), 2) for i, n in nodes.items()}
    orig = dict(level)
    for _ in range(len(nodes)):
        changed = False
        for e in g["edges"]:
            s, t = e["source"], e["target"]
            if s in level and t in level and level[s] > level[t]:
                level[t] = level[s]
                changed = True
        if not changed:
            break
    fixes = [i for i in nodes if level[i] != orig[i]]
    for i in fixes:
        print(f"{nodes[i]['name']}: {NAME[orig[i]]} -> {NAME[level[i]]}")
    print(f"{len(fixes)} difficulty fixes" + ("" if args.apply else " (dry run; use --apply)"))
    if args.apply:
        for i in fixes:
            n = nodes[i]
            neo4j_service.update_concept_node(args.catalog, i, n["name"], n.get("description") or "", NAME[level[i]])
        print("Applied.")


if __name__ == "__main__":
    main()
