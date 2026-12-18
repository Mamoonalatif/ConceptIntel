"""Deterministic learning insights over the concept graph + mastery scores:

- student concept map: every concept coloured by the student's mastery;
- prerequisite-gap diagnosis: when a student is weak on concept B, is the real cause a weak
  (or never-assessed) prerequisite A further up the graph? Edge direction is
  source = prerequisite -> target = dependent (see knowledge_graph/services.py);
- class heatmap: which concepts the class as a whole is weak on, for the teacher.

Pure functions over plain lists/dicts so they are unit-testable without Neo4j. No LLM: a
diagnosis must be explainable ("A is weak, B depends on A"), not a model's guess.
"""
from typing import Dict, List, Optional, Tuple

from app.core import depth as depth_rules

WEAK = 65.0       # same threshold as the revision plan (adaptive_engine.service)
STRUGGLING = 40.0
MAX_DEPTH = 4


def status_for(score: Optional[float], depth: Optional[str] = None) -> str:
    """untested / struggling / developing / solid. The cut-offs follow how deeply the course teaches the concept
    (an Intro concept is solid sooner, a Detailed one later); no depth means the usual Core cut-offs."""
    if score is None:
        return "untested"
    if score < (STRUGGLING if depth is None else depth_rules.struggling_at(depth)):
        return "struggling"
    if score < (WEAK if depth is None else depth_rules.solid_at(depth)):
        return "developing"
    return "solid"


def _parents(edges: List[dict]) -> Dict[str, List[str]]:
    parents: Dict[str, List[str]] = {}
    for e in edges:
        parents.setdefault(e["target"], []).append(e["source"])
    return parents


def _ancestors(parents: Dict[str, List[str]], node: str) -> List[Tuple[str, int]]:
    """Transitive prerequisites with their distance, nearest first (cycle-safe)."""
    seen, out, frontier = {node}, [], [node]
    for depth in range(1, MAX_DEPTH + 1):
        nxt = []
        for n in frontier:
            for p in parents.get(n, []):
                if p not in seen:
                    seen.add(p)
                    out.append((p, depth))
                    nxt.append(p)
        frontier = nxt
    return out


def diagnose_gaps(nodes: List[dict], edges: List[dict], mastery: Dict[str, Tuple[float, int]]) -> List[dict]:
    """mastery: concept_node_id -> (score, evidence_count). One diagnosis per weak concept."""
    names = {n["id"]: n.get("name") or n["id"] for n in nodes}
    depth_of = {n["id"]: n.get("depth") for n in nodes}
    parents = _parents(edges)

    def weak_at(i: str) -> float:
        return WEAK if depth_of.get(i) is None else depth_rules.solid_at(depth_of[i])

    def score_of(i: str) -> Optional[float]:
        m = mastery.get(i)
        return m[0] if m and m[1] > 0 else None

    out = []
    for nid, (score, evidence) in mastery.items():
        if evidence <= 0 or nid not in names or score >= weak_at(nid):
            continue
        anc = _ancestors(parents, nid)
        weak_anc = [a for a, _ in anc if score_of(a) is not None and score_of(a) < weak_at(a)]
        # Root causes = weak prerequisites that have no weak prerequisite of their own: fix
        # those first, the ones above them will follow.
        weak_set = set(weak_anc)
        roots = [a for a in weak_anc if not any(p in weak_set for p in parents.get(a, []))]
        untested = [a for a, d in anc if score_of(a) is None and d == 1]
        causes = [{"concept_node_id": a, "concept_name": names[a], "score": round(score_of(a), 1), "untested": False}
                  for a in roots]
        if not causes:
            causes = [{"concept_node_id": a, "concept_name": names[a], "score": None, "untested": True}
                      for a in untested]
        if roots:
            top = causes[0]
            message = (f"Your difficulty with {names[nid]} likely starts earlier: {top['concept_name']} "
                       f"(score {top['score']:.0f}) is a prerequisite and is still weak. Revise it first.")
        elif causes:
            message = (f"{names[nid]} depends on {causes[0]['concept_name']}, which you have not been assessed on yet, "
                       f"so it may be the hidden gap. Try it first.")
        else:
            message = f"No prerequisite looks weak, so the problem seems specific to {names[nid]} itself."
        out.append({
            "concept_node_id": nid, "concept_name": names[nid], "score": round(score, 1),
            "root_causes": causes, "message": message, "prerequisite_related": bool(roots or untested),
        })
    out.sort(key=lambda d: (not d["prerequisite_related"], d["score"]))
    return out


def build_student_map(nodes: List[dict], edges: List[dict], mastery: Dict[str, Tuple[float, int]]) -> dict:
    diagnoses = diagnose_gaps(nodes, edges, mastery)
    root_ids = {c["concept_node_id"] for d in diagnoses for c in d["root_causes"] if not c["untested"]}
    out_nodes = []
    for n in nodes:
        m = mastery.get(n["id"])
        score = round(m[0], 1) if m and m[1] > 0 else None
        out_nodes.append({
            "id": n["id"], "name": n.get("name"), "description": n.get("description"),
            "difficulty": n.get("difficulty"), "mastery": score, "status": status_for(score, n.get("depth")), "depth": depth_rules.norm(n.get("depth")),
            "evidence_count": m[1] if m else 0, "is_root_cause": n["id"] in root_ids,
        })
    assessed = [x["mastery"] for x in out_nodes if x["mastery"] is not None]
    return {
        "nodes": out_nodes,
        "edges": [{"source": e["source"], "target": e["target"]} for e in edges],
        "diagnoses": diagnoses,
        "summary": {
            "total": len(out_nodes), "assessed": len(assessed),
            "solid": sum(1 for x in out_nodes if x["status"] == "solid"),
            "weak": sum(1 for x in out_nodes if x["status"] in ("developing", "struggling")),
            "untested": sum(1 for x in out_nodes if x["status"] == "untested"),
        },
    }


def build_heatmap(nodes: List[dict], rows: List[Tuple[str, int, float, int]], enrolled: int) -> List[dict]:
    """rows: (concept_node_id, student_id, score, evidence_count) for the whole class."""
    by_concept: Dict[str, List[float]] = {}
    for cid, _sid, score, ev in rows:
        if ev > 0:
            by_concept.setdefault(cid, []).append(score)
    out = []
    for n in nodes:
        scores = by_concept.get(n["id"], [])
        cut = WEAK if n.get("depth") is None else depth_rules.solid_at(n.get("depth"))
        weak = sum(1 for s in scores if s < cut)
        out.append({
            "concept_node_id": n["id"], "concept_name": n.get("name"),
            "students_assessed": len(scores), "enrolled": enrolled,
            "average": round(sum(scores) / len(scores), 1) if scores else None,
            "weak_students": weak,
            "weak_percent": round(100 * weak / len(scores)) if scores else None,
        })
    # Weakest first; concepts nobody has been assessed on go last (nothing to act on yet).
    out.sort(key=lambda r: (r["weak_percent"] is None, -(r["weak_percent"] or 0),
                            r["average"] if r["average"] is not None else 101))
    return out
