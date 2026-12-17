"""Model-comparison results for the admin page: reads the reports `scripts/benchmark_models.py` writes, shows which
model the app is using right now (never any key), and turns a teacher's filled-in blind rating sheet into accuracy
per model. No AI calls; everything lives as small files in backend/benchmarks/."""
import csv
import io
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from app.config import settings

BENCH_DIR = Path(__file__).resolve().parent.parent.parent / "benchmarks"
MAX_UPLOAD_BYTES = 1_000_000


def _real(value: str) -> bool:
    return bool(value) and not value.startswith("your_")


def active_config() -> Dict[str, Any]:
    """Which provider/models the app calls right now. Reports names only, never keys."""
    if _real(settings.FIREWORKS_API_KEY):
        return {"provider": "Fireworks AI", "text_model": settings.FIREWORKS_MODEL,
                "game_model": settings.FIREWORKS_GAME_MODEL, "paid": True}
    if settings.GEMINI_DIRECT:
        return {"provider": "Google Gemini (free tier)", "text_model": settings.GENERATION_MODEL,
                "game_model": settings.GENERATION_MODEL, "paid": False}
    return {"provider": "OpenRouter", "text_model": settings.GENERATION_MODEL,
            "game_model": settings.GENERATION_MODEL, "paid": True}


def _cells(line: str) -> List[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_report(text: str, name: str) -> Dict[str, Any]:
    """Structured view of one model_comparison_*.md file (generic over its columns)."""
    run = re.search(r"Run:\s*([^|\n]+?)\s*(?:\||\n)", text)
    runs = re.search(r"runs per model:\s*(\d+)", text)
    source = re.search(r"input:\s*([^\n]+)", text)
    lines = text.splitlines()
    table: List[Dict[str, str]] = []
    headers: List[str] = []
    for i, line in enumerate(lines):
        if line.startswith("| Model") and i + 2 < len(lines):
            headers = _cells(line)
            for row in lines[i + 2:]:
                if not row.startswith("|"):
                    break
                cells = _cells(row)
                if len(cells) == len(headers):
                    table.append(dict(zip(headers, cells)))
            break
    errors = {m.group(1): m.group(2)[:300] for m in re.finditer(r"\*\*(.+?) errors:\*\* ([^\n]+)", text)}
    return {
        "name": name,
        "run_at": run.group(1).strip() if run else "",
        "runs_per_model": int(runs.group(1)) if runs else None,
        "input": source.group(1).strip() if source else "",
        "columns": headers,
        "rows": table,
        "errors": errors,
    }


def list_reports(limit: int = 10) -> List[Dict[str, Any]]:
    files = sorted(BENCH_DIR.glob("model_comparison_*.md"), reverse=True)[:limit]
    out = []
    for f in files:
        try:
            out.append(parse_report(f.read_text(encoding="utf-8", errors="ignore"), f.name))
        except OSError:
            continue
    return out


_RATING_WORDS = (("correct", "correct"), ("wrong", "wrong"), ("incorrect", "wrong"), ("unclear", "unclear"))


def _normalise_rating(value: str) -> str:
    v = (value or "").strip().lower()
    if not v:
        return ""
    for word, label in _RATING_WORDS:
        if v.startswith(word):
            return label
    return "?"  # something was typed but it is not one of the three answers


def parse_key(text: str) -> Dict[str, str]:
    """'Set A = gemini-2.5-flash' lines -> {'A': 'gemini-2.5-flash'}."""
    return {m.group(1).upper(): m.group(2).strip()
            for m in re.finditer(r"^\s*Set\s+([A-Za-z])\s*=\s*(.+?)\s*$", text, re.M)}


def score_ratings(sheet_csv: str, key_text: str) -> Dict[str, Any]:
    """Accuracy per model from the teacher's rated blind sheet. accuracy = correct / (correct + wrong); 'unclear'
    and unrated rows are counted but kept out of the percentage so they cannot flatter either model."""
    key = parse_key(key_text)
    if not key:
        raise ValueError("The key file has no 'Set A = model' lines.")
    reader = csv.DictReader(io.StringIO(sheet_csv.lstrip("﻿")))
    rating_col = next((c for c in (reader.fieldnames or []) if c and c.lower().startswith("rating")), None)
    if not reader.fieldnames or "Set" not in reader.fieldnames or not rating_col:
        raise ValueError("The sheet needs 'Set' and 'Rating' columns (use the sheet the benchmark wrote).")
    stats = {m: {"model": m, "total": 0, "correct": 0, "wrong": 0, "unclear": 0, "unrated": 0, "invalid": 0}
             for m in key.values()}
    for row in reader:
        model = key.get((row.get("Set") or "").strip().upper())
        if model is None:
            raise ValueError(f"The sheet has a set ('{row.get('Set')}') that the key does not list.")
        s = stats[model]
        s["total"] += 1
        r = _normalise_rating(row.get(rating_col, ""))
        if r == "":
            s["unrated"] += 1
        elif r == "?":
            s["invalid"] += 1
        else:
            s[r] += 1
    models = []
    for s in stats.values():
        judged = s["correct"] + s["wrong"]
        models.append(dict(s, accuracy=round(100 * s["correct"] / judged, 1) if judged else None))
    return {"scored_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "models": models}


def save_ratings(result: Dict[str, Any]) -> str:
    BENCH_DIR.mkdir(exist_ok=True)
    path = BENCH_DIR / f"ratings_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(result, indent=1), encoding="utf-8")
    return path.name


def list_ratings(limit: int = 10) -> List[Dict[str, Any]]:
    out = []
    for f in sorted(BENCH_DIR.glob("ratings_*.json"), reverse=True)[:limit]:
        try:
            out.append(dict(json.loads(f.read_text(encoding="utf-8")), name=f.name))
        except (OSError, ValueError):
            continue
    return out
