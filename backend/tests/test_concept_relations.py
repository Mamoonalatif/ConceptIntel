"""Typed concept relations: allow-listed, resolved to real concepts, de-duplicated, never a repeat of a prerequisite."""
from app.curriculum.hierarchy import _merge_chunk_results, build_hierarchy_diff

OUTLINE = [{"number": 1, "title": "Data Structures", "topics": ["Linear"]}]


def _c(name, prereqs=(), relations=()):
    return {"name": name, "topic": "Linear", "description": f"{name} desc", "chapter_notes": "n",
            "difficulty": "Easy", "importance_score": 5, "learning_outcomes": "", "prerequisites": list(prereqs),
            "relations": list(relations)}


def _diff(cands):
    return build_hierarchy_diff(OUTLINE, {1: cands}, [], [], embed=None, judge=None, delta=lambda items: {})


def _rels(diff):
    return {(r.source, r.target, r.type) for r in diff.relations}


def test_valid_relations_are_kept_with_direction():
    d = _diff([_c("Stack"), _c("Push Operation", relations=[{"type": "PART_OF", "target": "Stack"}]),
               _c("Browser History", relations=[{"type": "example of", "target": "Stack"}])])
    assert _rels(d) == {("Push Operation", "Stack", "PART_OF"), ("Browser History", "Stack", "EXAMPLE_OF")}


def test_symmetric_relation_is_stored_once():
    d = _diff([_c("Stack", relations=[{"type": "CONTRASTS_WITH", "target": "Queue"}]),
               _c("Queue", relations=[{"type": "CONTRASTS_WITH", "target": "Stack"}])])
    assert _rels(d) == {("Queue", "Stack", "CONTRASTS_WITH")}


def test_bad_relations_are_dropped():
    d = _diff([_c("Stack", relations=[
        {"type": "LOVES", "target": "Queue"},          # type not allowed
        {"type": "RELATED_TO", "target": "Ghost"},     # target is not a concept
        {"type": "RELATED_TO", "target": "Stack"},     # self-link
        "garbage", {"type": "RELATED_TO"}]), _c("Queue")])
    assert d.relations == []


def test_relation_that_repeats_a_prerequisite_is_dropped():
    d = _diff([_c("Array"), _c("Stack", prereqs=["Array"], relations=[{"type": "RELATED_TO", "target": "Array"}])])
    assert d.relations == []


def test_per_concept_cap_limits_noise():
    names = [f"C{i}" for i in range(10)]
    d = _diff([_c("Hub", relations=[{"type": "RELATED_TO", "target": n} for n in names])] + [_c(n) for n in names])
    assert len(d.relations) == 4


def test_chunk_merge_unions_relations():
    out = _merge_chunk_results([{"concepts": [_c("Stack", relations=[{"type": "PART_OF", "target": "A"}])]},
                                {"concepts": [_c("Stack", relations=[{"type": "RELATED_TO", "target": "B"}])]}], ["Linear"])
    assert len(out[0]["relations"]) == 2
