"""Difficulty vocabulary shared by content generation and games.

The value can arrive from a client, from a Neo4j concept property, or be missing entirely,
so normalisation is permissive: any casing is accepted and anything unknown becomes "Medium".
"""
from typing import Optional

VALID_DIFFICULTIES = ("Easy", "Medium", "Hard")


def normalize_difficulty(value: Optional[str]) -> str:
    """Accepts any casing, falls back to Medium."""
    if not value:
        return "Medium"
    cleaned = str(value).strip().capitalize()
    return cleaned if cleaned in VALID_DIFFICULTIES else "Medium"
