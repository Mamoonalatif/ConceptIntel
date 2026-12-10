"""API contract guard: proves a backend refactor did not change anything the frontend can see.

The frontend only depends on the HTTP surface (paths, methods, request/response shapes). This
script dumps FastAPI's generated OpenAPI document and compares it with the committed baseline
`api_contract.json`.

    python scripts/api_contract.py            # compare current code with the baseline (exit 1 on any difference)
    python scripts/api_contract.py --save     # accept the current API as the new baseline (do this on purpose, after
                                              # an intentional API change, together with the frontend change)
Moving code between files/functions never changes this document; renaming a route, a field or a status code does.
"""
import difflib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

BASELINE = Path(__file__).resolve().parent.parent / "api_contract.json"


def current_spec() -> str:
    from app.main import app
    return json.dumps(app.openapi(), sort_keys=True, indent=1)


def main() -> int:
    spec = current_spec()
    if "--save" in sys.argv:
        BASELINE.write_text(spec, encoding="utf-8")
        print(f"Baseline saved: {BASELINE.name}")
        return 0
    if not BASELINE.exists():
        print("No baseline yet - run with --save first.")
        return 2
    old = BASELINE.read_text(encoding="utf-8")
    if old == spec:
        data = json.loads(spec)
        print(f"API UNCHANGED: {len(data['paths'])} paths, {sum(len(v) for v in data['paths'].values())} operations.")
        return 0
    diff = list(difflib.unified_diff(old.splitlines(), spec.splitlines(), "baseline", "current", lineterm="", n=1))
    print("API CHANGED - the frontend may be affected:")
    print("\n".join(diff[:80]))
    return 1


if __name__ == "__main__":
    sys.exit(main())
