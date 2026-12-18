from app.curriculum.hierarchy import clean_prerequisites
from app.content_processing.schemas import ConceptDiffItem


def _items(spec):
    return {n: ConceptDiffItem(name=n, description="", difficulty="Medium", importance_score=5,
                               learning_outcomes="", prerequisites=list(p), is_new=True)
            for n, p in spec.items()}


def test_redundant_shortcut_is_removed_but_real_chain_kept():
    items = _items({"A": [], "B": ["A"], "C": ["B", "A"]})
    clean_prerequisites(items, {"A": 1, "B": 1, "C": 2})
    assert items["C"].prerequisites == ["B"]
    assert items["B"].prerequisites == ["A"]


def test_two_real_prerequisites_are_both_kept():
    items = _items({"Loops": [], "If": [], "Nested": ["Loops", "If"]})
    clean_prerequisites(items, {"Loops": 1, "If": 1, "Nested": 2})
    assert sorted(items["Nested"].prerequisites) == ["If", "Loops"]


def test_later_chapter_prerequisite_is_dropped():
    items = _items({"A": ["B"], "B": []})
    clean_prerequisites(items, {"A": 1, "B": 3})
    assert items["A"].prerequisites == []


def test_loop_is_broken_and_existing_concepts_untouched():
    items = _items({"A": ["B"], "B": ["A", "Existing"]})
    clean_prerequisites(items, {"A": 1, "B": 1})
    assert not (("B" in items["A"].prerequisites) and ("A" in items["B"].prerequisites))
    assert "Existing" in items["B"].prerequisites
