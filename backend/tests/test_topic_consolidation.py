"""Extra ('not in outline') topics are consolidated: one parent per concept, few new topics, never a lost concept."""
from app.curriculum.hierarchy import consolidate_extra_topics

OUTLINE = ["Loops", "Decisions"]
CHAPTER = {"number": 4, "title": "Loops"}


def _c(name, topic, extra=True):
    return {"name": name, "topic": topic, "extra_topic": extra}


def _concepts():
    return [
        _c("Opening a File", "Files"), _c("Closing a File", "File Handling"), _c("Text File", "File"),
        _c("Binary File", "Files"), _c("Running Total", "Totals"), _c("Break Statement", "Loop Control", extra=False),
    ]


def test_related_extras_share_one_new_topic_and_fitting_ones_join_the_outline():
    answer = {"assignments": [
        {"concept": "Opening a File", "topic": "File Handling"}, {"concept": "Closing a File", "topic": "File Handling"},
        {"concept": "Text File", "topic": "File Handling"}, {"concept": "Binary File", "topic": "File Handling"},
        {"concept": "Running Total", "topic": "Loops"},
    ]}
    out = {c["name"]: c for c in consolidate_extra_topics(_concepts(), OUTLINE, CHAPTER, "PF", lambda s, u: answer)}
    assert {out[n]["topic"] for n in ("Opening a File", "Closing a File", "Text File", "Binary File")} == {"File Handling"}
    assert out["Running Total"]["topic"] == "Loops" and out["Running Total"]["extra_topic"] is False
    assert out["Break Statement"]["topic"] == "Loop Control"  # concepts already placed are not touched


def test_a_failing_ai_call_keeps_the_run_and_still_groups_similar_names():
    def boom(s, u):
        raise RuntimeError("model busy")
    out = consolidate_extra_topics(_concepts(), OUTLINE, CHAPTER, "PF", boom)
    assert len(out) == 6 and all(c["topic"] for c in out)
    assert out[0]["topic"] == out[2]["topic"] == out[3]["topic"]  # Files / File grouped by name similarity


def test_a_single_concept_new_topic_is_folded_into_a_neighbour():
    answer = {"assignments": [{"concept": n, "topic": "File Handling"} for n in ("Opening a File", "Closing a File", "Text File")]
              + [{"concept": "Binary File", "topic": "File Types"}]}
    out = {c["name"]: c for c in consolidate_extra_topics(_concepts(), OUTLINE, CHAPTER, "PF", lambda s, u: answer)}
    assert out["Binary File"]["topic"] == "File Handling"


def test_nothing_extra_means_no_ai_call():
    calls = []
    cs = [_c("Loops", "Loops", extra=False)]
    consolidate_extra_topics(cs, OUTLINE, CHAPTER, "PF", lambda s, u: calls.append(1) or {})
    assert calls == []
