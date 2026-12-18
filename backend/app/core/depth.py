"""How deeply the course teaches a concept (Intro / Core / Detailed) and what that changes:

- mastery: an Intro concept counts as solid at a lower score and weighs less in the overall progress figure; a
  Detailed one needs a higher score and weighs more;
- generated quizzes and study material: aimed at awareness, the normal level, or in-depth understanding.

A concept with no depth set (older graphs) is treated as Core, so nothing changes for it."""
from typing import Dict, Optional

DEPTHS = ("Intro", "Core", "Detailed")
WEIGHT: Dict[str, float] = {"Intro": 0.5, "Core": 1.0, "Detailed": 1.5}
SOLID_AT: Dict[str, float] = {"Intro": 50.0, "Core": 65.0, "Detailed": 75.0}
STRUGGLING_AT: Dict[str, float] = {"Intro": 30.0, "Core": 40.0, "Detailed": 50.0}

_INSTRUCTION = {
    "Intro": ("COURSE DEPTH: INTRO. The course only introduces this concept. Test awareness: what it is, what it is for, "
              "and how to recognise it. Do not ask for detailed procedures, edge cases or multi-step problems."),
    "Detailed": ("COURSE DEPTH: DETAILED. The course teaches this concept in depth. Include questions on how and why it "
                 "works, edge cases and common mistakes, and at least some that apply it to a new situation."),
}


def norm(depth: Optional[str]) -> str:
    d = (depth or "").strip().capitalize()
    return d if d in DEPTHS else "Core"


def weight(depth: Optional[str]) -> float:
    return WEIGHT[norm(depth)]


def solid_at(depth: Optional[str]) -> float:
    return SOLID_AT[norm(depth)]


def struggling_at(depth: Optional[str]) -> float:
    return STRUGGLING_AT[norm(depth)]


def instruction(depth: Optional[str]) -> str:
    """Text to add to a generation request; empty for Core, so the usual material is unchanged."""
    return _INSTRUCTION.get(norm(depth), "")
