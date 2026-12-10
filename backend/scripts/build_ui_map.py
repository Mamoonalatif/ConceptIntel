"""Builds the "which button calls which backend code" map and keeps it in sync.

What it does (read-only on the frontend - nothing in frontend/ is ever modified):
  1. Reads frontend/src/services/api.ts  -> every  <xService>.<fn>  and the HTTP call it makes.
  2. Scans frontend pages/components     -> where each service function is used: the file, the
     handler function and (when it can be found) the button / label that triggers it.
  3. Looks up the FastAPI route handler for each call -> module:function in backend/app.
  4. Writes  backend/docs/UI_TO_API_MAP.md  (a table you can search), and
  5. with --annotate, (re)writes one comment line above every route handler:
         # UI→API: CourseDetail.tsx · "Post" button (handlePost) → announcementService.create
     Those lines are generated - run this script again instead of editing them by hand.

Usage (from backend/):
    python scripts/build_ui_map.py               # write the markdown map only
    python scripts/build_ui_map.py --annotate    # also refresh the comments above route handlers
"""
import inspect
import re
import sys
from collections import defaultdict
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
FRONTEND_SRC = BACKEND.parent / "frontend" / "src"
MARK = "# UI→API:"

CALL_RE = re.compile(r"api\.(get|post|put|patch|delete)\(\s*([`'\"])(.+?)\2", re.S)
URL_RE = re.compile(r"`\$\{API_URL\}(/[^`]*)`")
SERVICE_START = re.compile(r"^export const (\w+) = \{")
METHOD_START = re.compile(r"^  (\w+): (?:async )?(?:\(|<|\w+ =>)")
USE_RE = re.compile(r"\b(\w+Service)\.(\w+)\(")
FUNC_RE = re.compile(r"^\s*(?:export\s+)?(?:const\s+(\w+)\s*=\s*(?:useCallback\()?(?:async\s*)?(?:\(|\w+\s*=>)|(?:async\s+)?function\s+(\w+)\s*\()")


def norm_path(p: str) -> str:
    p = re.sub(r"\$\{[^}]*\}", "{}", p).split("?")[0]
    p = re.sub(r"\{[^}]*\}", "{}", p)
    if p.startswith("/api/"):
        p = p[4:]
    return p.rstrip("/") or "/"


def parse_services():
    """{(service, fn): [(VERB, normalised_path)]} from services/api.ts."""
    calls = defaultdict(list)
    service = fn = None
    body: list = []

    def flush():
        if service and fn:
            text = "\n".join(body)
            for m in CALL_RE.finditer(text):
                calls[(service, fn)].append((m.group(1).upper(), norm_path(m.group(3))))
            for m in URL_RE.finditer(text):
                calls[(service, fn)].append(("GET", norm_path(m.group(1))))
            if "fetch(" in text:
                for m in re.finditer(r"fetch\(\s*`\$\{API_URL\}(/[^`]*)`", text):
                    calls[(service, fn)].append(("*", norm_path(m.group(1))))

    for line in (FRONTEND_SRC / "services" / "api.ts").read_text(encoding="utf-8").splitlines():
        m = SERVICE_START.match(line)
        if m:
            flush(); service, fn, body = m.group(1), None, []
            continue
        m = METHOD_START.match(line)
        if m and service:
            flush(); fn, body = m.group(1), [line]
            continue
        body.append(line)
    flush()
    return calls


def parse_usages():
    """{(service, fn): [(relative file, handler, label)]} from pages/components."""
    uses = defaultdict(list)
    for path in sorted(FRONTEND_SRC.rglob("*.ts*")):
        rel = path.relative_to(FRONTEND_SRC).as_posix()
        if rel.startswith("services/") or rel.endswith(".d.ts"):
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        text = "\n".join(lines)
        for i, line in enumerate(lines):
            for m in USE_RE.finditer(line):
                handler = None
                for j in range(i, -1, -1):
                    fm = FUNC_RE.match(lines[j])
                    if fm:
                        handler = fm.group(1) or fm.group(2)
                        break
                label = find_label(text, handler) if handler else None
                key = (m.group(1), m.group(2))
                item = (rel, handler or "(module level)", label)
                if item not in uses[key]:
                    uses[key].append(item)
    return uses


def find_label(text: str, handler: str):
    """Best-effort button text: the words inside the element whose onClick/onSubmit calls `handler`."""
    m = re.search(r"on(?:Click|Submit)=\{[^}]*\b" + re.escape(handler) + r"\b[^}]*\}", text)
    if not m:
        return None
    tail = text[m.end(): m.end() + 500]
    gt = re.search(r"(?<![=\-])>", tail)      # end of the opening tag (skip the '>' inside '=>' arrows)
    if not gt:
        return None
    seg = tail[gt.end():]
    seg = re.split(r"</(?:button|a|label)>", seg)[0]
    seg = re.sub(r"<[^>]*>", " ", seg)
    if "{" in seg or "(" in seg:        # conditional label like {busy ? 'Saving...' : 'Save'}: take the first Capitalised phrase
        runs = re.findall(r"[A-Z][A-Za-z' &/-]{2,}", seg)
        seg = runs[0].strip() if runs else ""
    seg = re.split(r"[){};/*=]", seg)[0]       # stop at code punctuation - what's left is plain button text
    seg = " ".join(seg.split())
    if 3 <= len(seg) <= 36 and re.fullmatch(r"[A-Za-z0-9 ,'&.!?-]+", seg):
        return seg
    t = re.search(r'title="([^"]+)"', text[max(0, m.start() - 200): m.end() + 200])
    return t.group(1) if t else None


def backend_routes():
    """{(VERB, normalised path): (module, function, file, first_line)} for every route."""
    from fastapi.routing import APIRoute
    from app.main import app
    out = {}
    for r in app.routes:
        if not isinstance(r, APIRoute):
            continue
        fn = inspect.unwrap(r.endpoint)
        try:
            lines, start = inspect.getsourcelines(r.endpoint)
            src = inspect.getsourcefile(r.endpoint)
        except (OSError, TypeError):
            continue
        for verb in r.methods - {"HEAD", "OPTIONS"}:
            out[(verb, norm_path(r.path))] = (fn.__module__, fn.__name__, src, start)
    return out


def main(annotate: bool) -> None:
    calls, uses, routes = parse_services(), parse_usages(), backend_routes()
    rows = []
    per_handler = defaultdict(list)       # (file, line) -> [comment text]
    unmatched = []
    for (service, fn), verbs in sorted(calls.items()):
        refs = uses.get((service, fn), [])
        for verb, path in verbs:
            hit = routes.get((verb, path)) or (routes.get(("GET", path)) if verb == "*" else None) \
                or next((v for (vb, p), v in routes.items() if p == path), None)
            if not hit:
                unmatched.append((service, fn, verb, path))
                continue
            module, func, src, start = hit
            for rel, handler, label in refs or [("(not used by any page yet)", "", None)]:
                shown = f'"{label}" button ({handler})' if label else (f"{handler}()" if handler else "")
                rows.append((rel, shown, f"{service}.{fn}", f"{verb} {path}", f"{module}:{func}"))
                if refs:
                    comment = f"{MARK} {Path(rel).name} · {shown} → {service}.{fn}"
                    per_handler[(src, start)].append(comment)

    docs = BACKEND / "docs"
    docs.mkdir(exist_ok=True)
    out = ["# UI → API map", "",
           "Generated by `python scripts/build_ui_map.py` - do not edit by hand.",
           "Read a row as: *this page/component, this button or handler, calls this service function, which sends this "
           "HTTP request, which is served by this backend function.*", "",
           "| Frontend file | Button / handler | Service call | HTTP request | Backend function |",
           "|---|---|---|---|---|"]
    for r in sorted(set(rows)):
        out.append("| " + " | ".join(c.replace("|", "\\|") for c in r) + " |")
    if unmatched:
        out += ["", "## Service calls with no matching backend route", ""]
        out += [f"- `{s}.{f}` → {v} {p}" for s, f, v, p in unmatched]
    (docs / "UI_TO_API_MAP.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"MAP rows={len(set(rows))} unmatched={len(unmatched)} routes_with_ui={len(per_handler)}/{len(routes)}")

    if not annotate:
        return
    by_file = defaultdict(list)
    for (src, start), comments in per_handler.items():
        by_file[src].append((start, sorted(set(comments))[:4]))
    for src, items in by_file.items():
        lines = Path(src).read_text(encoding="utf-8").split("\n")
        for start, comments in sorted(items, reverse=True):
            idx = start - 1
            while idx > 0 and lines[idx - 1].startswith(MARK):
                del lines[idx - 1]
                idx -= 1
            indent = re.match(r"\s*", lines[idx]).group(0)
            lines[idx:idx] = [indent + c for c in comments]
        Path(src).write_text("\n".join(lines), encoding="utf-8")
    print(f"ANNOTATED {len(by_file)} files")


if __name__ == "__main__":
    main("--annotate" in sys.argv)
