"""A tiny "something changed" counter so every open browser can refresh itself within seconds.

Any successful write (POST/PUT/PATCH/DELETE) bumps the counter. Each browser asks GET /api/sync/version every few seconds
and, when the number moved, re-reads its data. The counter carries no data, so the endpoint needs no login.
Per-process, like the rest of this deployment (one backend process); several workers would need Redis here."""
import itertools
import uuid

from fastapi import APIRouter

_counter = itertools.count(1)
_version = 0
_BOOT = uuid.uuid4().hex[:8]  # changes on every backend start: the counter restarts at 0, so a browser must not trust old stamps

router = APIRouter(prefix="/sync", tags=["Sync"])


def bump() -> None:
    global _version
    _version = next(_counter)


@router.get("/version")
def get_version() -> dict:
    return {"version": _version, "boot": _BOOT}
