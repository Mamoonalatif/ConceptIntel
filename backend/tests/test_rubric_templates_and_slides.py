import io

from pptx import Presentation

from app.content_generation.routes.library import build_pptx
from app.content_generation.schemas import GenerateContentRequest
from app.rubric_templates import service
from app.rubric_templates.builtin import ASSIGNMENT_CRITERIA, QUIZ_CRITERIA


def test_standard_rubrics_are_detailed():
    for criteria in (ASSIGNMENT_CRITERIA, QUIZ_CRITERIA):
        assert len(criteria) >= 5
        for c in criteria:
            assert [l["label"] for l in c["levels"]] == ["Excellent", "Good", "Fair", "Poor"]
            assert c["levels"][0]["points"] == c["max_points"]
            assert all(l["description"] for l in c["levels"])
    assert sum(c["max_points"] for c in ASSIGNMENT_CRITERIA) == 100


def test_template_replaces_assignment_criteria_and_names_the_concept():
    draft = {"title": "A", "instructions": "x", "points": 10, "criteria": [{"title": "old", "max_points": 10, "levels": []}]}
    out = service.apply(None, 1, "assignment", -1, draft, "Loops", "CLO-02")
    assert out["points"] == 100 and out["rubric_template"].startswith("Standard")
    assert all(c["clo_code"] == "CLO-02" for c in out["criteria"])
    assert "{concept}" not in str(out["criteria"]) and "Loops" in str(out["criteria"])


def test_quiz_gets_the_rubric_beside_its_questions():
    out = service.apply(None, 1, "quiz", -2, {"questions": []}, "Loops", None)
    assert out["rubric"]["criteria"] and out["questions"] == []


def test_slide_request_is_bounded_and_deck_exports():
    req = GenerateContentRequest(concept_node_id="n", concept_name="c", content_type="slides", slide_count=99)
    assert req.slide_count == 20
    deck = Presentation(io.BytesIO(build_pptx("T", [{"title": "One", "bullets": ["a"], "speaker_notes": "n"}, {"title": "Two", "bullets": ["b", "c"]}])))
    texts = [sh.text_frame.text for sh in deck.slides[1].shapes if sh.has_text_frame]
    assert len(deck.slides) == 2 and "Two" in texts and any("b" in t and "c" in t for t in texts)
    assert deck.slides[0].notes_slide.notes_text_frame.text == "n"


def test_slide_diagram_is_kept_when_valid_dropped_when_malformed_and_exported():
    import io
    from pptx import Presentation
    from app.content_generation.schemas import SlideOut
    from app.content_generation.routes.library import build_pptx

    ok = SlideOut(title="Build", bullets=["a"], diagram={"type": "flow", "steps": ["Write", "Compile", "Run"]})
    table = SlideOut(title="Types", bullets=["b"], diagram={"type": "table", "headers": ["A", "B"], "rows": [["1", "2"]]})
    bad = SlideOut(title="Bad", bullets=["c"], diagram={"type": "flow", "steps": ["only one"]})
    ragged = SlideOut(title="Ragged", bullets=["d"], diagram={"type": "table", "headers": ["A", "B"], "rows": [["1"]]})
    assert ok.diagram and table.diagram and bad.diagram is None and ragged.diagram is None
    deck = Presentation(io.BytesIO(build_pptx("T", [SlideOut(title="T", bullets=["t"]).model_dump(), ok.model_dump(), table.model_dump()])))
    assert any(sh.has_table for sh in deck.slides[2].shapes)
    flow_text = [sh.text_frame.text for sh in deck.slides[1].shapes if sh.has_text_frame]
    assert "Compile" in flow_text
