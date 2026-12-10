"""Concept-name rules: blacklist of never-a-concept names, normalisation and dedup keys.

Everything here is pure string logic (no I/O): the junk-name blacklist and patterns,
`normalize_concept_name` (canonical single-line form), `_dedup_key` (aggressive
"is this the same concept?" comparison key) and `_is_never_a_concept`.
"""
import re

# Names that are never concepts no matter how confidently the model proposes them.
# Compared against the normalized (lowercased, whitespace-collapsed) name. This is a
# backstop for the prompt, not a replacement for it - every entry here was actually
# observed in this project's own Neo4j graph.
_NEVER_A_CONCEPT = {
    # syllabus / bibliographic metadata
    "credit hours", "contact hours", "code", "course code", "semester", "semester no",
    "text and material", "textbook", "text book", "reference book", "reference books",
    "prerequisite", "prerequisite course", "instructor", "office hours", "grading policy",
    "marks distribution", "course title", "edition", "publisher", "author",
    # rubric / assessment vocabulary
    "group participation", "individual performance", "equipment handling", "viva",
    "presentation", "attendance", "assignment", "quiz", "midterm", "final exam",
    # content-free abstractions
    "introduction", "overview", "basics", "fundamental", "fundamentals", "core concepts",
    "summary", "conclusion", "chapter", "topics", "contents", "objectives", "example",
    "note", "figure", "table", "results", "methodology",
    # Discourse/transition words - a poorly-OCR'd or garbled source can hand the
    # extractor a sentence fragment starting with one of these, and it gets proposed
    # as a "concept" verbatim. All observed live in this project's own Neo4j graph
    # (a Digital Logic Design catalog had 20+ of these as top-level nodes): they are
    # connectives, never topics, in any subject.
    "however", "therefore", "nevertheless", "nonetheless", "although", "because",
    "before", "during", "finally", "furthermore", "indeed", "instead", "likewise",
    "obviously", "otherwise", "rather", "similarly", "suppose", "assuming", "assume",
    "unfortunately", "unlike", "whatever", "conversely", "consequently", "moreover",
    "meanwhile", "regardless", "besides", "additionally", "accordingly", "consider",
    "another", "except", "possible", "typically", "verbally", "actually", "formally",
    "equivalently", "essential", "important", "luckily", "theoretically",
}

# Patterns for administrative junk that an exact blacklist can't catch, because the
# noise words appear inside a longer string. All observed in the live graph:
# "Code \nPHY", "Applied Physics \nSemester No", "Modulus Chap".
# Regex patterns for junk names that cannot be listed literally.
_NEVER_A_CONCEPT_PATTERNS = [
    re.compile(r"^(course\s+)?code\b", re.I),          # "Code PHY"
    re.compile(r"\bsemester\s*(no|number)?\b", re.I),  # "Applied Physics Semester No"
    re.compile(r"\bcredit\s+hours?\b", re.I),
    re.compile(r"\bcontact\s+hours?\b", re.I),
    # \d+ not \d* on purpose: with \d* this also matched any concept whose name merely
    # ENDS in one of these words, silently deleting legitimate concepts like
    # "Cross Section", "Conic Section" or "Control Unit".
    re.compile(r"\b(chap|chapter|sec|section|unit|week|lecture)\s*\.?\s*\d+$", re.I),
    re.compile(r"^(page|slide)\s*\d+", re.I),
    re.compile(r"^[A-Z]{2,4}[\s\-]?\d{3,4}$"),         # bare course codes: "PHY 101", "CS-101"
    re.compile(r"^\W+$"),                              # punctuation-only
    # OCR/extraction noise: the same letter repeated 3+ times in a row is
    # essentially never a real word in any language this app targets - observed
    # live as "EEEEEEEE FFFFFFFFFFFFFFFFFFFFFFF" and similar garbage proposed as
    # a concept name from a badly-scanned source.
    re.compile(r"(.)\1{2,}", re.I),
]

# Collapses any run of whitespace (including the literal newlines that put 52 broken
# names like "Code \nPHY" into the live graph) into single spaces.
_WS_RUN = re.compile(r"\s+")

# Everything that is not a letter, digit or space. Removed when building the dedup
# key so "Bernoulli's Principle" and "Bernoullis Principle" collapse to one concept.
_NON_ALNUM = re.compile(r"[^a-z0-9 ]+")


def _dedup_key(name: str) -> str:
    """Aggressive comparison key for 'is this the same concept?'.

    Punctuation is stripped and a trailing plural 's' is removed from each word, so
    all of these collapse to one key: "Function", "Functions", "function's".
    This is the check that stops the graph accumulating several rows for what a
    teacher considers a single topic - the specific complaint that motivated it was
    a course carrying multiple separate "Functions" nodes.

    Used ONLY for comparison; the displayed name is always the canonical one.
    """
    base = _NON_ALNUM.sub("", _WS_RUN.sub(" ", (name or "").lower())).strip()
    words = [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in base.split()]
    return " ".join(words)


def _is_never_a_concept(name: str) -> bool:
    """True if the name is on the blacklist or matches a junk pattern (administrative/filler text)."""
    key = (name or "").strip().lower()
    if key in _NEVER_A_CONCEPT:
        return True
    if _dedup_key(name) in {_dedup_key(n) for n in _NEVER_A_CONCEPT}:
        return True
    return any(p.search(name or "") for p in _NEVER_A_CONCEPT_PATTERNS)


def normalize_concept_name(name: str) -> str:
    """Canonical form of a concept name: single line, no leading list markers or
    numbering, no surrounding punctuation, whitespace collapsed.

    Applied to every extracted name AND every prerequisite reference, because the
    Neo4j node id is derived from the name (knowledge_graph/services.build_node_id)
    and MERGE keys on it - so "Functions" and "Functions " are two different nodes.
    """
    if not name:
        return ""
    cleaned = _WS_RUN.sub(" ", str(name)).strip()
    cleaned = re.sub(r"^[\-\*•–—]+\s*", "", cleaned)   # leading bullets/dashes
    cleaned = re.sub(r"^\d+[\.\)]\s*", "", cleaned)                     # leading "3." / "3)"
    return cleaned.strip(" .;:,-").strip()
