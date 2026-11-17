"""Finds (and optionally deletes) junk concepts already sitting in the live Neo4j graph.

The extraction filter (generation_service._is_never_a_concept) only stops NEW junk like
"Credit Hours", "Code PHY" or "Textbook" from being proposed. Nodes that got in before the
filter existed stay in the graph forever, because an approved revision only ever adds.
This script applies the same filter to what is already stored.

SAFE BY DEFAULT: with no flags it only LISTS what it would delete. Nothing is changed
until you pass --apply, and it saves a JSON backup of the graph first.

Run from backend/:
    python scripts/prune_junk_concepts.py --catalog 5            # dry run (list only)
    python scripts/prune_junk_concepts.py --catalog 5 --apply    # back up, then delete
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.content_processing.generation_service import _is_never_a_concept, normalize_concept_name  # noqa: E402
from app.knowledge_graph.services import neo4j_service  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--catalog", type=int, required=True, help="catalog (subject) id, e.g. 5 for PF101")
    ap.add_argument("--apply", action="store_true", help="actually delete (default: list only)")
    args = ap.parse_args()

    graph = neo4j_service.get_catalog_graph(args.catalog, strict=True)
    junk = [n for n in graph["nodes"] if _is_never_a_concept(normalize_concept_name(n["name"]))]

    print(f"Catalog {args.catalog}: {len(graph['nodes'])} concepts, {len(junk)} match the junk filter.")
    for n in junk:
        print("  -", normalize_concept_name(n["name"]), f"[{n['id']!r}]")
    if not junk:
        return
    if not args.apply:
        print("\nDry run - nothing deleted. Re-run with --apply to remove them.")
        return

    backup = Path(__file__).resolve().parent.parent / "benchmarks" / f"graph_backup_catalog{args.catalog}_{datetime.now():%Y%m%d_%H%M%S}.json"
    backup.parent.mkdir(exist_ok=True)
    backup.write_text(json.dumps(graph, indent=1, default=str), encoding="utf-8")
    print(f"Backup written to {backup}")

    for n in junk:
        neo4j_service.delete_concept_node(args.catalog, n["id"])
    print(f"Deleted {len(junk)} concept(s).")


if __name__ == "__main__":
    main()
