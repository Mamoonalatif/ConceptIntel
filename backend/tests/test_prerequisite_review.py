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
