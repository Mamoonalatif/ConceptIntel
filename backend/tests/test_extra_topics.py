"""Concepts the book teaches but the outline lacks become flagged 'extra' topics, never misfiled under another topic."""
from app.curriculum.hierarchy import _merge_chunk_results, build_hierarchy_diff

TOPICS = ["Conditional Statements", "Loops"]


def _c(name, topic, suggested=""):
    return {"name": name, "topic": topic, "suggested_topic": suggested, "description": f"{name} desc",
            "chapter_notes": "notes", "difficulty": "Easy", "importance_score": 5, "learning_outcomes": "",
            "prerequisites": []}


def test_outline_topic_is_matched_not_extra():
    out = _merge_chunk_results([{"concepts": [_c("While Loops", "Loops")]}], TOPICS)
    assert out[0]["topic"] == "Loops" and not out[0]["extra_topic"]


def test_not_in_outline_uses_the_suggested_topic():
    out = _merge_chunk_results([{"concepts": [_c("Recursion", "NOT IN OUTLINE", "Recursion")]}], TOPICS)
    assert out[0]["topic"] == "Recursion" and out[0]["extra_topic"] is True


def test_suggestion_equal_to_an_outline_topic_is_not_extra():
    out = _merge_chunk_results([{"concepts": [_c("For Loops", "NOT IN OUTLINE", "loops")]}], TOPICS)
    assert out[0]["topic"] == "Loops" and not out[0]["extra_topic"]


def test_no_topic_at_all_falls_back_to_an_outline_topic():
    out = _merge_chunk_results([{"concepts": [_c("If Statement", "Conditional Statements"), _c("Odd One", "")]}], TOPICS)
    odd = next(c for c in out if c["name"] == "Odd One")
    assert odd["topic"] in TOPICS and not odd["extra_topic"]


def test_diff_lists_extra_topics_flagged_and_links_concepts_to_them():
    outline = [{"number": 3, "title": "Control Flow", "topics": TOPICS}]
    cands = {3: _merge_chunk_results([{"concepts": [_c("While Loops", "Loops"),
                                                      _c("Recursion", "NOT IN OUTLINE", "Recursion")]}], TOPICS)}
    diff = build_hierarchy_diff(outline, cands, [], [], embed=None, judge=None, delta=lambda items: {})
    assert [(t.name, t.extra) for t in diff.chapters[0].topics] == [
        ("Conditional Statements", False), ("Loops", False), ("Recursion", True)]
    assert any(l.topic_name == "Recursion" and l.concept_name == "Recursion" for l in diff.topic_links)
