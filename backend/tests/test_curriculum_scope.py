from app.curriculum.scope import build_concept_scope

MATERIAL = {
    "name": "Boolean Variable", "description": "A variable that is true or false.",
    "contexts": [
        {"chapter_number": 3, "summary": "", "learning_outcomes": "", "adds_nothing": True},
        {"chapter_number": 1, "summary": "Introduced as a single bit.", "adds_nothing": False},
        {"chapter_number": 2, "summary": "Operands of AND/OR.", "adds_nothing": False},
    ],
}


def test_single_chapter_scope_uses_only_that_chapter():
    s = build_concept_scope(MATERIAL, [1])
    assert s.covered and s.chapters == [1]
    assert "single bit" in s.grounding and "AND/OR" not in s.grounding


def test_all_chapters_scope_orders_by_chapter_and_skips_empty_contexts():
    s = build_concept_scope(MATERIAL, None)
    assert s.chapters == [1, 2, 3]
    assert s.grounding.splitlines() == ["In chapter 1: Introduced as a single bit.", "In chapter 2: Operands of AND/OR."]


def test_empty_context_chapter_still_covers_the_concept():
    s = build_concept_scope(MATERIAL, [3])
    assert s.covered and s.chapters == [3] and s.grounding == ""
    assert s.description == "A variable that is true or false."


def test_concept_not_taught_in_requested_chapters():
    s = build_concept_scope(MATERIAL, [7])
    assert not s.covered
    assert not build_concept_scope({}, None).covered
