"""Model-comparison page backend: report parsing, rating scoring, active-model report (never a key)."""
import pytest

from app.model_eval import routes, service

REPORT = """# Concept-extraction model comparison

Run: 2026-10-01 10:00  |  runs per model: 2  |  input: file chapter1.txt

| Model | Valid JSON | Latency (s) | Concepts | Grounded % |
|---|---|---|---|---|
| gemini-2.5-flash | 2/2 | 4.1 | 12.0 | 92 |
| accounts/fireworks/models/qwen3 | 2/2 | 2.0 | 14.5 | 95 |

Lower is better for: latency.

**gemini-2.5-flash errors:** RateLimitError: 429
"""


def test_parse_report_reads_table_run_info_and_errors():
    r = service.parse_report(REPORT, "model_comparison_x.md")
    assert r["run_at"] == "2026-10-01 10:00" and r["runs_per_model"] == 2 and r["input"] == "file chapter1.txt"
    assert r["columns"][0] == "Model" and len(r["rows"]) == 2
    assert r["rows"][1]["Grounded %"] == "95"
    assert "429" in r["errors"]["gemini-2.5-flash"]


def test_parse_report_handles_the_real_old_report_format():
    from pathlib import Path
    old = sorted(Path(service.BENCH_DIR).glob("model_comparison_*.md"))
    if not old:
        pytest.skip("no report files")
    r = service.parse_report(old[0].read_text(encoding="utf-8"), old[0].name)
    assert r["rows"] and r["columns"][0] == "Model"


SHEET = ("Set,Concept,Description,Rating (correct / wrong / unclear),Notes\n"
         "A,Variable,x,correct,\nA,Loop,x,Correct,\nA,Ghost,x,wrong,\nA,Maybe,x,unclear,\nA,Skipped,x,,\n"
         "B,Array,x,correct,\nB,Stack,x,WRONG - not in book,\nB,Queue,x,wrong,\nB,Typo,x,yes,\n")
KEY = "Set A = gemini-2.5-flash\nSet B = accounts/fireworks/models/qwen3\n"


def test_score_ratings_accuracy_excludes_unclear_and_unrated():
    r = service.score_ratings(SHEET, KEY)
    a, b = r["models"]
    assert (a["model"], a["correct"], a["wrong"], a["unclear"], a["unrated"]) == ("gemini-2.5-flash", 2, 1, 1, 1)
    assert a["accuracy"] == 66.7
    assert b["correct"] == 1 and b["wrong"] == 2 and b["invalid"] == 1 and b["accuracy"] == 33.3


def test_score_ratings_rejects_bad_input():
    with pytest.raises(ValueError):
        service.score_ratings(SHEET, "nothing useful")
    with pytest.raises(ValueError):
        service.score_ratings("Concept,Rating\nx,correct\n", KEY)
    with pytest.raises(ValueError):
        service.score_ratings(SHEET.replace("B,Array", "C,Array"), KEY)


def test_active_config_names_models_but_never_a_key(monkeypatch):
    monkeypatch.setattr(service.settings, "FIREWORKS_API_KEY", "fw_SECRET123")
    cfg = service.active_config()
    assert cfg["provider"] == "Fireworks AI" and cfg["paid"] is True
    assert "SECRET" not in str(cfg)
    monkeypatch.setattr(service.settings, "FIREWORKS_API_KEY", "your_key_here")
    monkeypatch.setattr(service.settings, "GEMINI_DIRECT", True)
    assert service.active_config()["paid"] is False


def test_endpoints_are_admin_only():
    from fastapi.routing import APIRoute
    for route in routes.router.routes:
        assert isinstance(route, APIRoute)
        assert any(d.call.__name__ == "get_current_admin" for d in route.dependant.dependencies), route.path


def test_database_down_answers_503_with_a_plain_message():
    from fastapi.testclient import TestClient
    from sqlalchemy.exc import OperationalError
    from app.main import app

    @app.get("/__db_down_probe")
    def probe():
        raise OperationalError("select 1", {}, Exception("could not translate host name"))

    r = TestClient(app, raise_server_exceptions=False).get("/__db_down_probe")
    assert r.status_code == 503 and "database can't be reached" in r.json()["detail"]
