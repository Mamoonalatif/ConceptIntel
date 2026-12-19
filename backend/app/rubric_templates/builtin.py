"""The standard detailed rubrics shipped with the platform, used when a teacher has not made their own.

Each criterion has four performance levels (Excellent / Good / Fair / Poor) with a written descriptor for each, so the
same wording grades every student. "{concept}" in a description is replaced with the concept the item is about."""
from typing import Any, Dict, List

LEVEL_LABELS = [("Excellent", 1.0), ("Good", 0.75), ("Fair", 0.5), ("Poor", 0.25)]


def _criterion(title: str, description: str, points: float, descriptors: List[str]) -> Dict[str, Any]:
    return {
        "title": title, "description": description, "max_points": points,
        "levels": [
            {"label": label, "points": round(points * share, 2), "description": text}
            for (label, share), text in zip(LEVEL_LABELS, descriptors)
        ],
    }


ASSIGNMENT_CRITERIA: List[Dict[str, Any]] = [
    _criterion(
        "Correctness and completeness",
        "Does the submission do everything the brief asks for, and does it work for {concept}?",
        25,
        ["Every requirement is met and the result is fully correct, including the less obvious cases.",
         "Nearly all requirements are met; one or two small errors that do not change the main result.",
         "About half the requirements are met, or the main result is partly wrong.",
         "Most requirements are missing or the result is wrong or does not run."],
    ),
    _criterion(
        "Understanding of the concept",
        "Shows a clear grasp of {concept} and the ideas it builds on, not just a copied pattern.",
        20,
        ["Explains {concept} accurately in their own words and uses it correctly in every part.",
         "Understands {concept} with minor gaps or one small misuse.",
         "Basic understanding; some parts are used without knowing why they work.",
         "Misunderstands {concept} or applies it incorrectly throughout."],
    ),
    _criterion(
        "Problem-solving approach and design",
        "The plan behind the solution: how the problem was broken down and the choices made.",
        15,
        ["A clear, well-reasoned plan; steps are in a sensible order and choices are justified.",
         "A sound plan with a few unexplained choices.",
         "A partial plan; the solution works by trial rather than design.",
         "No visible plan; the work is disorganised."],
    ),
    _criterion(
        "Quality and style of the work",
        "Readable, tidy and consistent: meaningful names, layout, comments where they help, no needless repetition.",
        15,
        ["Clean and consistent throughout; easy for someone else to read and change.",
         "Mostly clean; a few unclear names or untidy parts.",
         "Hard to follow in places; inconsistent naming or layout.",
         "Very hard to read; no sign of care for style."],
    ),
    _criterion(
        "Testing and edge cases",
        "Evidence the work was checked, including unusual or boundary inputs.",
        15,
        ["Tests several normal and edge cases and shows the results; problems found were fixed.",
         "Tests the normal cases and some edge cases.",
         "Tests only one or two simple cases.",
         "No evidence of testing."],
    ),
    _criterion(
        "Documentation and communication",
        "How well the submission explains itself: description, assumptions, how to run it, and how it was checked.",
        10,
        ["Complete, clear write-up covering approach, assumptions and how to run or check it.",
         "Clear write-up with one small omission.",
         "Thin or unclear write-up; the reader has to guess.",
         "No write-up."],
    ),
]


QUIZ_CRITERIA: List[Dict[str, Any]] = [
    _criterion(
        "Recall of key facts and terms",
        "Knows the definitions, terms and facts of {concept}.",
        20,
        ["Recalls all key terms and facts accurately.",
         "Recalls most terms and facts; one or two slips.",
         "Recalls some terms; several are missing or mixed up.",
         "Cannot recall the basic terms or facts."],
    ),
    _criterion(
        "Conceptual understanding",
        "Understands why {concept} works the way it does, not just what it is called.",
        25,
        ["Explains the reasoning behind {concept} and relates it to neighbouring ideas.",
         "Understands the main reasoning with small gaps.",
         "Knows the idea in outline; the reasoning is shaky.",
         "No sign of understanding beyond the words."],
    ),
    _criterion(
        "Application to new situations",
        "Uses {concept} to answer questions that are not just a repeat of the lecture example.",
        25,
        ["Applies {concept} correctly to unfamiliar situations.",
         "Applies it correctly to familiar situations and some new ones.",
         "Applies it only when the question looks like an example already seen.",
         "Cannot apply {concept} to a question."],
    ),
    _criterion(
        "Analysis and reasoning",
        "Compares options, follows multi-step reasoning and spots what a tricky option gets wrong.",
        20,
        ["Reasons through multi-step and edge-case questions and rejects the tempting wrong answers for the right reasons.",
         "Handles most multi-step questions; occasionally picks a tempting wrong option.",
         "Manages one-step questions only.",
         "Guesses; no visible reasoning."],
    ),
    _criterion(
        "Accuracy and care",
        "Avoids the common mistakes with {concept}: misread questions, dropped conditions, mixed-up terms.",
        10,
        ["No careless errors.",
         "One careless error.",
         "Several careless errors.",
         "Frequent careless errors."],
    ),
]


def builtin_templates() -> List[Dict[str, Any]]:
    """Ids are negative so they can never clash with a teacher's own templates."""
    return [
        {"id": -1, "name": "Standard detailed rubric - assignment", "applies_to": "assignment", "criteria": ASSIGNMENT_CRITERIA, "builtin": True},
        {"id": -2, "name": "Standard detailed rubric - quiz", "applies_to": "quiz", "criteria": QUIZ_CRITERIA, "builtin": True},
    ]
