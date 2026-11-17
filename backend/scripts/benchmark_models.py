"""Offline model comparison for concept extraction - evidence for choosing the generation model.

Standalone and side-effect free: it sends the app's REAL extraction prompt
(generation_service._build_system_prompt) to each candidate model on Google's
free tier, scores the raw answers, and writes a report. It does not touch the
database, Neo4j, the cache, or the running app, and it makes no paid calls.

Run from backend/:
    python scripts/benchmark_models.py
    python scripts/benchmark_models.py --models gemini-3.5-flash-lite gemini-2.5-flash --runs 3
    python scripts/benchmark_models.py --text applied_physics_notes.txt --in-price 0.10 --out-price 0.40

Metrics per model (averaged over runs):
  valid JSON rate   - answers that parsed and had a "concepts" list
  latency           - seconds per call
  tokens            - prompt / completion
  concepts          - how many were extracted
  junk rate         - share of concepts the app's own blacklist would reject (credit hours, textbook...)
  dangling prereqs  - prerequisites naming a concept that isn't in the answer
  duplicates/loops  - repeated concepts and self-prerequisites
  est. cost         - only if --in-price/--out-price (USD per 1M tokens) are given
"""
import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAI  # noqa: E402

from app.config import settings  # noqa: E402
from app.content_processing import generation_service as gs  # noqa: E402

DEFAULT_MODELS = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-2.5-flash"]
MIN_INTERVAL_SECONDS = 4.5  # stay under the free-tier 15 requests/minute cap

# Programming material mixed with course-outline noise, like a real upload would be.
SAMPLE_TEXT = """
Course Outline: Programming Fundamentals (PF101). Credit Hours: 3+1. Textbook: Starting Out with C++.
Grading: Group Participation 10%, Individual Performance 20%, Final Exam 50%.

Chapter 1: Computer Systems
A computer system has hardware and software. Hardware includes the central processing unit (CPU),
random-access memory (RAM), secondary storage, and input and output devices. The CPU repeats the
fetch-decode-execute cycle to run instructions. Memory stores data as bytes and bits.
Software is system software, such as an operating system, or application software.

Chapter 2: Programming Languages
Machine language is the only language a CPU executes directly. High-level programming languages such
as C++ are written as source code. A compiler translates source code into object code, and a linker
combines object code with the run-time library to produce an executable program. Syntax errors are
found at compile time; logical errors and run-time errors appear when the program runs.

Chapter 3: Variables and Data Types
A variable names a memory location. Every variable has a data type: integer data types store whole
numbers and floating-point data types store numbers with fractions. A variable definition reserves
memory. The assignment operator stores a value in a variable, and arithmetic operators compute values.
Standard input and output use cin and cout. Good programs follow input, processing, and output.

Chapter 4: Program Design
Top-down design breaks a problem into smaller steps shown in a hierarchy chart. Pseudocode describes
an algorithm in plain language before coding. Desk-checking traces the algorithm by hand to find
logical errors before the program is run.
""".strip()


def client_for(model: str) -> OpenAI:
    """Bare Gemini ids go to Google's free tier; 'vendor/model' ids go to OpenRouter (PAID per token)."""
    if "/" in model:
        return OpenAI(api_key=settings.OPENROUTER_API_KEY, base_url=settings.OPENROUTER_BASE_URL, timeout=120.0)
    return OpenAI(api_key=settings.GEMINI_API_KEY, base_url=gs.GEMINI_OPENAI_BASE_URL, timeout=90.0)


def openrouter_prices() -> dict:
    """{model_id: (usd_per_M_input, usd_per_M_output)} from OpenRouter's public model list."""
    import urllib.request
    data = json.load(urllib.request.urlopen("https://openrouter.ai/api/v1/models", timeout=30))["data"]
    return {m["id"]: (float(m["pricing"]["prompt"]) * 1e6, float(m["pricing"]["completion"]) * 1e6) for m in data}


def run_once(client: OpenAI, model: str, system_prompt: str, text: str):
    """One raw call, no retries, no cache. Returns (parsed_or_None, seconds, prompt_tokens, completion_tokens, error)."""
    started = time.monotonic()
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Analyze this educational content and extract concepts:\n\n{text}"},
            ],
            response_format={"type": "json_object"},
            temperature=0.15,
            max_tokens=8000,
            timeout=120.0,
            extra_body={"reasoning": {"exclude": True}} if "/" in model else {},
        )
    except Exception as e:  # noqa: BLE001 - we report every failure mode instead of crashing the benchmark
        return None, time.monotonic() - started, 0, 0, f"{type(e).__name__}: {str(e)[:160]}"
    elapsed = time.monotonic() - started
    usage = getattr(resp, "usage", None)
    p_tok = getattr(usage, "prompt_tokens", 0) or 0
    c_tok = getattr(usage, "completion_tokens", 0) or 0
    raw = resp.choices[0].message.content
    if not raw:
        return None, elapsed, p_tok, c_tok, f"empty content (finish_reason={resp.choices[0].finish_reason})"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        return None, elapsed, p_tok, c_tok, f"invalid JSON: {e}"
    if not isinstance(data.get("concepts"), list):
        return None, elapsed, p_tok, c_tok, "no 'concepts' list"
    return data, elapsed, p_tok, c_tok, None


def score(data: dict) -> dict:
    """Quality of the RAW answer, before the app's sanitizer cleans it up."""
    concepts = [c for c in data["concepts"] if isinstance(c, dict) and c.get("name")]
    names = [gs.normalize_concept_name(c["name"]) for c in concepts]
    keys = [gs._dedup_key(n) for n in names]
    junk = sum(1 for n in names if gs._is_never_a_concept(n))
    duplicates = len(keys) - len(set(keys))
    known = set(keys)
    dangling = loops = total_prereqs = 0
    for c, key in zip(concepts, keys):
        for p in c.get("prerequisites") or []:
            if not isinstance(p, str):
                continue
            total_prereqs += 1
            pk = gs._dedup_key(gs.normalize_concept_name(p))
            if pk == key:
                loops += 1
            elif pk not in known:
                dangling += 1
    with_desc = sum(1 for c in concepts if len(str(c.get("description") or "")) >= 30)
    return {
        "concepts": len(names),
        "junk": junk,
        "junk_rate": junk / len(names) if names else 0.0,
        "duplicates": duplicates,
        "loops": loops,
        "dangling": dangling,
        "prereqs": total_prereqs,
        "dangling_rate": dangling / total_prereqs if total_prereqs else 0.0,
        "desc_rate": with_desc / len(names) if names else 0.0,
    }


def mean(values):
    return statistics.mean(values) if values else 0.0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS,
                    help="bare ids (gemini-...) use Google's free tier; 'vendor/model' ids use OpenRouter and COST money")
    ap.add_argument("--runs", type=int, default=3, help="calls per model (default 3)")
    ap.add_argument("--text", help="path to a text file to extract from (default: built-in PF101 sample)")
    ap.add_argument("--in-price", type=float, help="USD per 1M input tokens, to estimate cost")
    ap.add_argument("--out-price", type=float, help="USD per 1M output tokens, to estimate cost")
    args = ap.parse_args()

    if not settings.GEMINI_API_KEY or settings.GEMINI_API_KEY.startswith("your_"):
        sys.exit("GEMINI_API_KEY is not set in backend/.env")

    text = Path(args.text).read_text(encoding="utf-8", errors="ignore") if args.text else SAMPLE_TEXT
    system_prompt = gs._build_system_prompt("Programming Fundamentals", "PF101", [], None)
    or_prices = openrouter_prices() if any("/" in m for m in args.models) else {}

    rows = []
    for model in args.models:
        print(f"\n== {model} ==")
        results, latencies, p_toks, c_toks, errors = [], [], [], [], []
        for i in range(args.runs):
            time.sleep(MIN_INTERVAL_SECONDS)
            data, secs, p_tok, c_tok, err = run_once(client_for(model), model, system_prompt, text)
            if err:
                errors.append(err)
                print(f"  run {i + 1}: FAILED in {secs:.1f}s - {err}")
                continue
            s = score(data)
            results.append(s)
            latencies.append(secs)
            p_toks.append(p_tok)
            c_toks.append(c_tok)
            print(f"  run {i + 1}: {secs:.1f}s, {s['concepts']} concepts, junk {s['junk']}, dangling {s['dangling']}/{s['prereqs']}")
        rows.append({
            "model": model, "ok": len(results), "runs": args.runs, "errors": errors,
            "latency": mean(latencies), "p_tok": mean(p_toks), "c_tok": mean(c_toks),
            "concepts": mean([r["concepts"] for r in results]),
            "junk_rate": mean([r["junk_rate"] for r in results]),
            "dangling_rate": mean([r["dangling_rate"] for r in results]),
            "dupes": mean([r["duplicates"] + r["loops"] for r in results]),
            "desc_rate": mean([r["desc_rate"] for r in results]),
        })
        if model in or_prices:
            in_p, out_p = or_prices[model]
            rows[-1]["cost"] = (rows[-1]["p_tok"] * in_p + rows[-1]["c_tok"] * out_p) / 1_000_000
        elif args.in_price is not None and args.out_price is not None:
            rows[-1]["cost"] = (rows[-1]["p_tok"] * args.in_price + rows[-1]["c_tok"] * args.out_price) / 1_000_000

    has_cost = any("cost" in r for r in rows)
    header = ["Model", "Valid JSON", "Latency (s)", "Tokens in/out", "Concepts", "Junk %", "Dangling prereq %", "Dupes+loops", "Described %"]
    if has_cost:
        header.append("Est. cost / call (USD)")
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for r in rows:
        cells = [
            r["model"], f"{r['ok']}/{r['runs']}", f"{r['latency']:.1f}", f"{r['p_tok']:.0f} / {r['c_tok']:.0f}",
            f"{r['concepts']:.1f}", f"{r['junk_rate'] * 100:.0f}", f"{r['dangling_rate'] * 100:.0f}",
            f"{r['dupes']:.1f}", f"{r['desc_rate'] * 100:.0f}",
        ]
        if has_cost:
            cells.append(f"{r.get('cost', 0):.5f}")
        lines.append("| " + " | ".join(cells) + " |")
    table = "\n".join(lines)

    out_dir = Path(__file__).resolve().parent.parent / "benchmarks"
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / f"model_comparison_{datetime.now():%Y%m%d_%H%M%S}.md"
    out_path.write_text(
        f"# Concept-extraction model comparison\n\nRun: {datetime.now():%Y-%m-%d %H:%M}  |  "
        f"runs per model: {args.runs}  |  input: {'file ' + args.text if args.text else 'built-in PF101 sample'}\n\n"
        f"{table}\n\nLower is better for: latency, junk %, dangling prereq %, dupes+loops. "
        f"Higher is better for: valid JSON, described %.\n"
        + "".join(f"\n**{r['model']} errors:** {'; '.join(r['errors'])}\n" for r in rows if r["errors"]),
        encoding="utf-8",
    )
    print("\n" + table)
    print(f"\nReport written to {out_path}")


if __name__ == "__main__":
    main()
