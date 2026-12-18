from app.content_processing.schemas import ConceptDiffItem
from app.curriculum.hierarchy import review_prerequisites


def _items(spec):
    return {n: ConceptDiffItem(name=n, description=n + " d", difficulty="Medium", importance_score=5,
                               learning_outcomes="", prerequisites=list(p), is_new=True)
            for n, p in spec.items()}


def test_rejected_links_are_removed_and_returned():
    items = _items({"Menus": ["switch", "cin"], "switch": [], "cin": []})

    def check(batch):
        return {b["id"]: b["needs"] != "switch" for b in batch}

    demoted = review_prerequisites(items, check)
    assert demoted == [("Menus", "switch")]
    assert items["Menus"].prerequisites == ["cin"]


def test_failed_call_or_missing_answer_keeps_links():
    items = _items({"B": ["A"], "A": []})

    def boom(batch):
        raise RuntimeError("down")

    assert review_prerequisites(items, boom) == []
    assert items["B"].prerequisites == ["A"]
    assert review_prerequisites(items, lambda b: {}) == []
    assert items["B"].prerequisites == ["A"]


def test_batch_where_almost_everything_fails_is_ignored():
    items = _items({"C": ["A", "B"], "A": [], "B": []})
    assert review_prerequisites(items, lambda b: {x["id"]: False for x in b}) == []
    assert items["C"].prerequisites == ["A", "B"]


def test_refine_adds_missing_prerequisite_and_moves_kind_of_out():
    from app.curriculum.hierarchy import refine_graph, reconcile_relations
    items = _items({"while Loop": [], "do-while Loop": [], "Computer Hardware": [], "Input Devices": ["Computer Hardware"]})
    chapters = {n: 1 for n in items}

    def refine(names, batch):
        return [{"concept": "do-while Loop", "needs": ["while Loop"], "kind_of": None, "part_of": None},
                {"concept": "Input Devices", "needs": [], "kind_of": None, "part_of": "Computer Hardware"},
                {"concept": "while Loop", "needs": ["Nonexistent"], "kind_of": None, "part_of": None},
                {"concept": "Computer Hardware", "needs": [], "kind_of": None, "part_of": None}]

    typed, changes = refine_graph(items, chapters, refine)
    assert items["do-while Loop"].prerequisites == ["while Loop"]
    assert items["Input Devices"].prerequisites == []
    assert items["while Loop"].prerequisites == []          # unknown names are ignored
    assert [(t.source, t.target, t.type) for t in typed] == [("Input Devices", "Computer Hardware", "PART_OF")]
    assert changes == {"added": 1, "removed": 1}
    assert reconcile_relations([], typed, items)[0].type == "PART_OF"


def test_refine_keeps_graph_when_the_answer_is_bad():
    from app.curriculum.hierarchy import refine_graph
    items = _items({"A": [], "B": ["A"], "C": ["B"]})
    chapters = {n: 1 for n in items}
    assert refine_graph(items, chapters, lambda n, b: [])[1] == {"added": 0, "removed": 0}

    def boom(n, b):
        raise RuntimeError("down")

    assert refine_graph(items, chapters, boom)[1] == {"added": 0, "removed": 0}
    assert items["C"].prerequisites == ["B"]


def test_non_concepts_and_combined_duplicates_are_dropped():
    from app.content_processing.schemas import TopicConceptLink
    from app.curriculum.hierarchy import drop_non_concepts
    items = _items({"Break Statement": [], "Continue Statement": [], "Break and Continue Statements": [],
                    "Increment and Decrement Operators": [], "Case Study: Calculating an Average": [],
                    "Common Program Errors": [], "Loops": ["Break and Continue Statements", "Break Statement"]})
    links = [TopicConceptLink(chapter_number=4, topic_name="T", concept_name=n) for n in items]
    contexts = {(n, 4): object() for n in items}
    dropped = drop_non_concepts(items, links, contexts)
    assert dropped == ["Break and Continue Statements", "Case Study: Calculating an Average", "Common Program Errors"]
    assert "Increment and Decrement Operators" in items          # a real combined concept stays
    assert items["Loops"].prerequisites == ["Break Statement"]
    assert all(lk.concept_name in items for lk in links) and all(k[0] in items for k in contexts)


def test_part_of_can_sit_beside_the_overview_prerequisite():
    from app.curriculum.hierarchy import refine_graph, reconcile_relations
    items = _items({"Computer Hardware": [], "Main Memory": []})
    chapters = {n: 1 for n in items}

    def refine(names, batch):
        return [{"concept": "Main Memory", "needs": ["Computer Hardware"], "kind_of": None, "part_of": "Computer Hardware"},
                {"concept": "Computer Hardware", "needs": [], "kind_of": None, "part_of": None}]

    typed, _ = refine_graph(items, chapters, refine)
    assert items["Main Memory"].prerequisites == ["Computer Hardware"]
    rels = reconcile_relations([], typed, items)
    assert [(r.source, r.target, r.type) for r in rels] == [("Main Memory", "Computer Hardware", "PART_OF")]


def test_lint_reports_the_mistakes_teachers_found():
    from app.content_processing.schemas import ConceptRelationItem
    from app.curriculum.hierarchy import lint_graph
    items = _items({"A": ["B"], "B": ["A"], "Whole": ["Part"], "Part": [], "Lonely": []})
    rels = [ConceptRelationItem(source="Part", target="Whole", type="PART_OF"),
            ConceptRelationItem(source="X", target="Y", type="PART_OF"),
            ConceptRelationItem(source="Y", target="X", type="PART_OF")]
    text = " | ".join(lint_graph(items, rels))
    assert "loop" in text and "also a prerequisite of it" in text and "each other's" in text and "'Lonely' has no link" in text
    assert lint_graph(_items({"A": [], "B": ["A"]}), []) == []


def test_overview_concept_is_added_for_a_group_of_siblings():
    from app.content_processing.schemas import TopicConceptLink
    from app.curriculum.hierarchy import add_overviews
    items = _items({"Integer Data Types": [], "Floating-Point Data Types": [], "char Data Type": [], "Loops": []})
    links = [TopicConceptLink(chapter_number=n, topic_name="T", concept_name=c)
             for n, c in [(2, "Integer Data Types"), (1, "Floating-Point Data Types"), (1, "char Data Type"), (3, "Loops")]]
    contexts, relations = {}, []

    def propose(payload):
        assert {p["name"] for p in payload} == set(items)
        return [{"name": "Data Types", "description": "What kind of value a variable holds.", "relation": "kind_of",
                 "members": ["integer data types", "Floating-Point Data Types", "char Data Type", "Nope"]},
                {"name": "Loops", "description": "dup", "relation": "kind_of", "members": ["Loops", "char Data Type"]},
                {"name": "Lonely", "description": "x", "relation": "kind_of", "members": ["Loops"]}]

    added = add_overviews(items, links, contexts, relations, propose)
    assert added == ["Data Types"]
    assert items["Integer Data Types"].prerequisites == ["Data Types"] and items["Data Types"].prerequisites == []
    assert [(lk.chapter_number, lk.concept_name) for lk in links if lk.concept_name == "Data Types"] == [(1, "Data Types")]
    assert ("Data Types", 1) in contexts
    assert sorted((r.source, r.type) for r in relations) == [("Floating-Point Data Types", "EXAMPLE_OF"),
                                                              ("Integer Data Types", "EXAMPLE_OF"), ("char Data Type", "EXAMPLE_OF")]

    def boom(payload):
        raise RuntimeError("down")

    assert add_overviews(items, links, contexts, relations, boom) == []


def test_prerequisite_notes_carry_reason_confidence_and_flag_doubt():
    from app.content_processing.schemas import ChapterContextItem, TopicConceptLink
    from app.curriculum.hierarchy import annotate_prerequisites, depth_from_topic
    items = _items({"Loops": [], "Nested Loops": ["Loops"], "Recursion": ["Loops"], "Arrays": ["Loops"]})
    links = [TopicConceptLink(chapter_number=1, topic_name="T", concept_name=n) for n in items]
    contexts = {("Nested Loops", 1): ChapterContextItem(concept_name="Nested Loops", chapter_number=1, summary="s",
                                                       evidence="text", evidence_section="Section 5.3")}

    def annotate(batch):
        by = {(b["concept"]): b["id"] for b in batch}
        return {by["Nested Loops"]: {"reason": "Needed because a nested loop is a loop inside a loop.", "confidence": 0.95},
                by["Recursion"]: {"reason": "Needed because ...", "confidence": 0.3},
                by["Arrays"]: {"reason": "", "confidence": "high"}}

    notes = {n.concept: n for n in annotate_prerequisites(items, contexts, links, annotate)}
    assert notes["Nested Loops"].confidence == 0.95 and not notes["Nested Loops"].review
    assert notes["Nested Loops"].source == "Section 5.3"
    assert notes["Recursion"].review and notes["Recursion"].confidence == 0.3
    assert notes["Arrays"].reason == "" and notes["Arrays"].confidence is None and notes["Arrays"].review

    def boom(batch):
        raise RuntimeError("down")

    assert all(n.review and n.confidence is None for n in annotate_prerequisites(items, contexts, links, boom))
    assert [depth_from_topic(t) for t in ("Introduction to Pointers", "Advanced Recursion", "Loops")] == ["Intro", "Detailed", "Core"]


def test_guide_coverage_lists_topics_without_a_real_concept():
    from app.curriculum.teacher_tools import guide_coverage
    rows = [{"topic": "Loops", "status": "covered", "concept": "while loop"},
            {"topic": "Pointers", "status": "covered", "concept": "Pointer Arithmetic"},   # concept does not exist
            {"topic": "Recursion", "status": "missing", "concept": ""}]
    out = guide_coverage("guide", ["While Loop", "Variables"], lambda g, n: rows)
    assert out["covered"] == [{"topic": "Loops", "concept": "While Loop"}]
    assert out["missing"] == ["Pointers", "Recursion"] and out["checked"] == 3


def test_depth_changes_mastery_status_progress_and_prompt():
    from app.adaptive_engine.insights import build_student_map, status_for
    from app.core import depth
    assert [status_for(55, d) for d in ("Intro", "Core", "Detailed")] == ["solid", "developing", "developing"]
    assert [status_for(70, d) for d in ("Intro", "Core", "Detailed")] == ["solid", "solid", "developing"]
    assert status_for(55) == "developing" and status_for(None, "Intro") == "untested"
    nodes = [{"id": "a", "name": "A", "depth": "Intro"}, {"id": "b", "name": "B", "depth": "Detailed"}, {"id": "c", "name": "C"}]
    out = build_student_map(nodes, [], {"a": (55.0, 1), "b": (70.0, 1), "c": (70.0, 1)})
    assert {n["id"]: n["status"] for n in out["nodes"]} == {"a": "solid", "b": "developing", "c": "solid"}
    assert depth.instruction("Core") == "" and depth.instruction(None) == "" and "INTRO" in depth.instruction("Intro")
    assert depth.weight("Detailed") == 1.5 and depth.weight("nonsense") == 1.0


def test_clo_links_are_synced_in_two_statements_not_two_per_concept(monkeypatch):
    from app.outcomes import services
    calls = []
    monkeypatch.setattr(services.neo4j_service, "query", lambda q, p=None, **k: calls.append((q, p)))
    services.sync_concept_clo_links_bulk(22, {"a": [1, 2], "b": [], "c": [3]})
    assert len(calls) == 2
    assert calls[0][1]["ids"] == ["a", "b", "c"] and len(calls[1][1]["rows"]) == 3
    calls.clear()
    services.sync_concept_clo_links_bulk(22, {})
    assert calls == []
