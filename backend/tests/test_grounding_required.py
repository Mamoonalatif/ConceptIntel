"""All generated content must be grounded: with no course material, generation is refused, not faked."""
import pytest

from app.rag import retrieval
from app.rag.retrieval import GroundingError, retrieve_or_raise


def test_no_material_raises_422(monkeypatch):
    monkeypatch.setattr(retrieval, "retrieve_for_concept", lambda *a, **k: [])
    with pytest.raises(GroundingError) as e:
        retrieve_or_raise(None, 1, "Pointers", "desc")
    assert e.value.status_code == 422 and "Pointers" in e.value.message


def test_search_failure_raises_503(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("embedding backend down")
    monkeypatch.setattr(retrieval, "retrieve_for_concept", boom)
    with pytest.raises(GroundingError) as e:
        retrieve_or_raise(None, 1, "Pointers")
    assert e.value.status_code == 503


def test_hits_are_returned(monkeypatch):
    monkeypatch.setattr(retrieval, "retrieve_for_concept", lambda *a, **k: [{"chunk_id": 1, "text": "x"}])
    assert retrieve_or_raise(None, 1, "Pointers") == [{"chunk_id": 1, "text": "x"}]
