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


# ── run guard: a run stops by itself instead of quietly spending credit ──

def _fake_call_json(monkeypatch, behaviour):
    """Replaces the model call under curriculum.llm; `behaviour(on_usage)` returns a dict or raises RuntimeError."""
    from app.curriculum import llm
    monkeypatch.setattr(llm, "_throttle_for_free_tier", lambda: None)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm, "_call_json", lambda *a, on_usage=None, **k: behaviour(on_usage))
    return llm


def test_run_stops_after_repeated_failures_without_more_calls(monkeypatch):
    calls = []

    def always_fails(on_usage):
        calls.append(1)
        on_usage(1000, 500)  # a broken reply is still billed
        raise RuntimeError("Outcomes AI call failed after 3 attempts: invalid JSON")

    llm = _fake_call_json(monkeypatch, always_fails)
    monkeypatch.setattr(llm.settings, "RUN_MAX_FAILED_ROUNDS", 3)
    guard, token = llm.begin_run_guard()
    try:
        with pytest.raises(llm.RunStopped) as e:
            llm.call_json("s", "u")
        assert "failed 3 times in a row" in str(e.value) and "saved" in str(e.value)
        assert len(calls) == 3  # not ROUNDS x attempts
        assert guard.tokens == 4500
    finally:
        llm.end_run_guard(token)


def test_a_success_resets_the_failure_count(monkeypatch):
    seq = iter([RuntimeError("busy"), RuntimeError("busy"), {"ok": 1}])

    def flaky(on_usage):
        item = next(seq)
        if isinstance(item, Exception):
            raise item
        return item

    llm = _fake_call_json(monkeypatch, flaky)
    monkeypatch.setattr(llm.settings, "RUN_MAX_FAILED_ROUNDS", 3)
    guard, token = llm.begin_run_guard()
    try:
        assert llm.call_json("s", "u") == {"ok": 1}
        assert guard.failed_in_a_row == 0
    finally:
        llm.end_run_guard(token)


def test_token_budget_stops_the_run_with_a_plain_message(monkeypatch):
    def costly(on_usage):
        on_usage(600, 400)
        return {"ok": 1}

    llm = _fake_call_json(monkeypatch, costly)
    monkeypatch.setattr(llm.settings, "RUN_MAX_TOKENS", 2500)
    guard, token = llm.begin_run_guard()
    try:
        llm.call_json("s", "u"); llm.call_json("s", "u")  # 2000 tokens used
        llm.call_json("s", "u")                            # 3000: allowed, the limit is checked before a call
        with pytest.raises(llm.RunStopped) as e:
            llm.call_json("s", "u")
        assert "limit of 2,500 tokens" in str(e.value) and "RUN_MAX_TOKENS" in str(e.value)
    finally:
        llm.end_run_guard(token)


def test_outside_a_run_nothing_is_limited(monkeypatch):
    llm = _fake_call_json(monkeypatch, lambda on_usage: {"ok": 1})
    assert llm.call_json("s", "u") == {"ok": 1}  # no guard active: other features are unaffected


def test_reasoning_is_turned_off_for_concept_extraction_only(monkeypatch):
    from app.content_processing.generation_service import client as c
    from app.curriculum import llm
    monkeypatch.setattr(llm.settings, "OPENROUTER_BASE_URL", "https://api.fireworks.ai/inference/v1")
    monkeypatch.setattr(llm.settings, "FIREWORKS_REASONING_EFFORT", "none")
    assert llm._concept_extra_body() == {"reasoning_effort": "none"}
    monkeypatch.setattr(llm.settings, "FIREWORKS_REASONING_EFFORT", "")
    assert llm._concept_extra_body() == {}
    monkeypatch.setattr(llm.settings, "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    assert llm._concept_extra_body() is None
    # the app-wide helper used by every other AI feature must stay untouched on Fireworks
    monkeypatch.setattr(c.settings, "GEMINI_DIRECT", False)
    monkeypatch.setattr(c.settings, "OPENROUTER_BASE_URL", "https://api.fireworks.ai/inference/v1")
    monkeypatch.setattr(c.settings, "FIREWORKS_REASONING_EFFORT", "none")
    assert c._reasoning_extra_body() == {}
