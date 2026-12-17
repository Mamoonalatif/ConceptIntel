import time
from types import SimpleNamespace

import pytest

from app.config import settings
from app.content_processing.generation_service import client as llm_client
from app.curriculum import hierarchy
from app.rag.chunking import chunk_document


class _Busy(Exception):
    status_code = 503


def test_extraction_chunks_are_much_bigger_than_retrieval_chunks():
    text = ("Loops repeat a block of code while a condition holds. " * 40 + "\n\n") * 120
    small = len(list(chunk_document(text)))
    big = len(list(chunk_document(text, target_tokens=hierarchy.EXTRACT_CHUNK_TOKENS,
                                  min_tokens=hierarchy.EXTRACT_MIN_CHUNK_TOKENS)))
    assert big < small


def test_busy_model_is_skipped_on_following_calls(monkeypatch):
    monkeypatch.setattr(settings, "GAME_FALLBACK_MODELS", "good-model", raising=False)
    calls = []

    class FakeCompletions:
        def create(self, *a, **kw):
            calls.append(kw["model"])
            if kw["model"] == "busy-model":
                raise _Busy()
            return SimpleNamespace(choices=[], usage=None)

    fake = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    wrapped = llm_client._with_model_fallback(fake)
    wrapped.chat.completions.create(model="busy-model", messages=[])
    wrapped.chat.completions.create(model="busy-model", messages=[])
    # first call tries busy-model then good-model; the second goes straight to good-model
    assert calls == ["busy-model", "good-model", "good-model"]


def test_generate_says_graph_db_is_down_without_starting_a_job(monkeypatch):
    from app.curriculum import routes
    monkeypatch.setattr(routes.service, "validate_generation_request", lambda *a, **k: [object()])
    monkeypatch.setattr(routes, "_catalog_id", lambda c: 1)
    monkeypatch.setattr(routes, "_teacher_course", lambda *a, **k: object())
    monkeypatch.setattr(routes.neo4j_service, "is_available", lambda: False)
    with pytest.raises(routes.HTTPException) as e:
        routes.generate_concepts(1, SimpleNamespace(chapter_ids=[1], teacher_notes=None), None, None, SimpleNamespace(id=1))
    assert e.value.status_code == 503
    assert "Neo4j" in e.value.detail and "safe" in e.value.detail


def test_list_values_from_the_model_become_text_not_a_crash():
    assert hierarchy._text(["Define a byte", "Convert to binary"], 300) == "Define a byte; Convert to binary"
    assert hierarchy._text(None, 300) == ""
    assert hierarchy._score("7") == 7 and hierarchy._score("high") == 5 and hierarchy._score(99) == 10


def test_finished_chunk_results_are_reused_after_a_failed_run(tmp_path, monkeypatch):
    monkeypatch.setattr(hierarchy, "_CACHE_DIR", str(tmp_path))
    chapter = {"number": 1, "title": "Loops", "topics": ["while"]}
    calls = []

    def llm(system, user):
        calls.append(1)
        return {"concepts": [{"topic": "while", "name": "While loop", "description": "Repeats.",
                              "learning_outcomes": ["a", "b"], "difficulty": "Easy", "importance_score": 5,
                              "prerequisites": [], "chapter_notes": ""}]}

    text = "A while loop repeats a block while a condition holds. " * 30
    hierarchy.extract_chapter_concepts(chapter, text, "PF", [], llm=llm)
    first = len(calls)
    hierarchy.extract_chapter_concepts(chapter, text, "PF", [], llm=llm)
    assert first >= 1 and len(calls) == first


# ── evidence links: a concept points back to the book passage it came from ──

def test_find_evidence_returns_verbatim_passage_for_name():
    from app.curriculum.hierarchy import find_evidence
    text = ("Programs read input. A variable is a named storage location in memory. It has a type and a value. "
            "Loops repeat statements.")
    ev = find_evidence(text, "Variable")
    assert ev.startswith("A variable is a named storage location")
    assert ev in text  # copied verbatim, never invented


def test_find_evidence_empty_when_no_real_match():
    from app.curriculum.hierarchy import find_evidence
    assert find_evidence("Loops repeat statements. Arrays hold values.", "Polymorphism", "", "") == ""
    assert find_evidence("", "Anything") == ""


def test_find_evidence_falls_back_to_notes_overlap():
    from app.curriculum.hierarchy import find_evidence
    text = "Intro text here. The compiler translates source code into machine instructions before execution begins. Other."
    ev = find_evidence(text, "Translator Step", "compiler translates source code into machine instructions before execution")
    assert "compiler translates source code" in ev


def test_extraction_attaches_evidence_to_diff_context():
    from app.curriculum import hierarchy
    chapter = {"number": 1, "title": "Basics", "topics": ["Variables"]}
    text = "A variable is a named storage location in memory. " * 5

    def llm(system, user):
        return {"concepts": [{"topic": "Variables", "name": "Variable", "description": "Named storage.",
                              "chapter_notes": "A variable stores a value.", "difficulty": "Easy",
                              "importance_score": 5, "learning_outcomes": "Use variables.",
                              "prerequisites": [], "relations": []}]}

    cands = hierarchy.extract_chapter_concepts(chapter, text, "PF", [], llm=llm)
    assert "named storage location" in cands[0]["evidence"]
    diff = hierarchy.build_hierarchy_diff(
        [chapter], {1: cands}, [], [], embed=None, judge=None, delta=lambda items: {})
    assert "named storage location" in diff.chapter_contexts[0].evidence
