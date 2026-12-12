"""The exam open/close window must be enforced when a student starts a new attempt."""
from datetime import datetime, timedelta
from types import SimpleNamespace

from app.exams.service import can_attempt


def _exam(opens=None, closes=None):
    return SimpleNamespace(status="Published", opens_at=opens, closes_at=closes, max_attempts=0, id=1)


def test_closed_exam_refuses_new_attempt():
    allowed, why = can_attempt(None, _exam(closes=datetime.utcnow() - timedelta(hours=1)), 1)
    assert not allowed and "closed" in why


def test_not_yet_open_exam_refuses_new_attempt():
    allowed, why = can_attempt(None, _exam(opens=datetime.utcnow() + timedelta(hours=1)), 1)
    assert not allowed and "opened yet" in why
