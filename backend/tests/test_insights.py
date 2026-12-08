from datetime import datetime, timedelta
from app.adaptive_engine.insights import build_heatmap, build_student_map, diagnose_gaps
from app.notifications.reminders import due_review_stage

NODES = [{"id": i, "name": i.upper()} for i in ("a", "b", "c", "d")]
EDGES = [{"source": "a", "target": "b"}, {"source": "b", "target": "c"}]


def test_root_cause_is_deepest_weak_prerequisite():
    d = diagnose_gaps(NODES, EDGES, {"a": (30, 2), "b": (50, 1), "c": (40, 1)})
    c = next(x for x in d if x["concept_node_id"] == "c")
    assert [r["concept_node_id"] for r in c["root_causes"]] == ["a"]
    assert c["prerequisite_related"]


def test_untested_prerequisite_is_flagged_and_isolated_weakness_is_honest():
    d = diagnose_gaps(NODES, EDGES, {"c": (40, 1)})
    assert d[0]["root_causes"][0]["untested"] is True
    d2 = diagnose_gaps(NODES, EDGES, {"a": (90, 2), "b": (80, 1), "c": (40, 1)})
    assert not d2[0]["root_causes"] and "specific" in d2[0]["message"]


def test_map_status_and_heatmap_order():
    m = build_student_map(NODES, EDGES, {"a": (30, 2), "b": (70, 1)})
    st = {n["id"]: n["status"] for n in m["nodes"]}
    assert st == {"a": "struggling", "b": "solid", "c": "untested", "d": "untested"}
    h = build_heatmap(NODES, [("a", 1, 30, 1), ("a", 2, 90, 1), ("b", 1, 20, 1)], 3)
    assert h[0]["concept_node_id"] == "b" and h[-1]["weak_percent"] is None


def test_review_stages():
    t0 = datetime(2026, 12, 1)
    assert due_review_stage(t0, t0 + timedelta(hours=5)) is None
    assert due_review_stage(t0, t0 + timedelta(days=1, hours=1)) == "d1"
    assert due_review_stage(t0, t0 + timedelta(days=3, hours=1)) == "d3"
    assert due_review_stage(t0, t0 + timedelta(days=5)) is None
