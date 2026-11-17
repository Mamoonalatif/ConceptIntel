import numpy as np

from app.curriculum import linking
from app.curriculum.hierarchy import _merge_chunk_results, build_hierarchy_diff
from app.curriculum.outline_parser import sanitize_structure

OUTLINE = [
    {"number": 1, "title": "Number Systems", "topics": ["Binary", "Conversions"]},
    {"number": 2, "title": "Boolean Algebra", "topics": ["Laws", "Simplification"]},
    {"number": 3, "title": "Logic Gates", "topics": ["Basic Gates"]},
]


def _vec(i, n=8):
    v = np.zeros(n, dtype=np.float32)
    v[i] = 1.0
    return v.tolist()


def make_embed(table):
    """Embeds by the text's leading name; unknown names get their own orthogonal axis."""
    axes = {}

    def embed(texts):
        out = []
        for t in texts:
            name = t.split(".")[0].strip().lower()
            base = table.get(name, name)
            axes.setdefault(base, len(axes))
            out.append(_vec(axes[base]))
        return out
    return embed


def cand(name, topic, notes="notes", desc="d", prereqs=()):
    return {"name": name, "topic": topic, "description": desc, "chapter_notes": notes,
            "difficulty": "Easy", "importance_score": 5, "learning_outcomes": "lo", "prerequisites": list(prereqs)}


def no_judge(a, b):
    raise AssertionError("judge should not be called")


# ── outline sanitising ───────────────────────────────────────────────────────

def test_sanitize_structure_renumbers_and_drops_assessment_rows():
    data = {"chapters": [
        {"number": 5, "title": "Mid-Term Examination", "topics": ["x"]},
        {"number": 9, "title": " 1. Number Systems ", "topics": ["Binary", "binary", "Revision", "Octal\n"]},
        {"number": 2, "title": "Boolean Algebra", "topics": []},
        {"title": "Number systems", "topics": ["Hex"]},     # same chapter listed twice -> merged
        "junk",
    ]}
    out = sanitize_structure(data)
    assert [c["number"] for c in out] == [1, 2]
    assert out[0]["title"] == "Number Systems"
    assert out[0]["topics"] == ["Binary", "Octal", "Hex"]
    assert sanitize_structure({"chapters": "nope"}) == []


# ── linking ──────────────────────────────────────────────────────────────────

def test_linking_exact_name_embedding_borderline_and_new():
    pool = [linking.Entry("Derivative", "rate of change"), linking.Entry("Stack", "lifo")]
    embed = make_embed({"differentiation": "derivative"})
    judged = []

    def judge(a, b):
        judged.append((a.name, b.name))
        return True

    cands = [linking.Entry("Derivatives"), linking.Entry("Differentiation"), linking.Entry("Queue")]
    res = linking.link_candidates(cands, pool, embed, judge, high=0.86)
    assert res == {"Derivatives": "Derivative", "Differentiation": "Derivative", "Queue": None}
    assert judged == []  # name match + similarity >= high never need the judge

    # borderline band calls the judge
    def mid_embed(texts):
        return [[1.0, 0.0] if "stack" in t.lower() else [0.8, 0.6] for t in texts]
    res = linking.link_candidates([linking.Entry("Pile")], [linking.Entry("Stack")], mid_embed, lambda a, b: True, high=0.86, low=0.72)
    assert res["Pile"] == "Stack"
    res = linking.link_candidates([linking.Entry("Pile")], [linking.Entry("Stack")], mid_embed, lambda a, b: False, high=0.86, low=0.72)
    assert res["Pile"] is None


def test_linking_new_candidate_joins_pool_for_later_duplicates():
    embed = make_embed({"xor gate": "xor"})
    res = linking.link_candidates([linking.Entry("XOR"), linking.Entry("XOR Gate")], [], embed, no_judge, high=0.86)
    assert res == {"XOR": None, "XOR Gate": "XOR"}


def test_linking_survives_embedding_failure():
    def boom(texts):
        raise RuntimeError("no key")
    res = linking.link_candidates([linking.Entry("Functions"), linking.Entry("Loops")], [linking.Entry("Function")], boom, no_judge, high=0.86)
    assert res == {"Functions": "Function", "Loops": None}


# ── extraction merge ─────────────────────────────────────────────────────────

def test_merge_chunk_results_unions_and_snaps_topics():
    chunks = [
        {"concepts": [{"name": "Binary Addition", "topic": "binary", "description": "short", "chapter_notes": "a.", "prerequisites": ["Bits"]}]},
        {"concepts": [{"name": "Binary Addition", "topic": "???", "description": "a longer description", "chapter_notes": "b.", "prerequisites": ["Carry"]},
                      {"name": "Octal", "topic": "nonsense", "description": "x", "chapter_notes": "", "prerequisites": []}]},
    ]
    out = {c["name"]: c for c in _merge_chunk_results(chunks, ["Binary", "Conversions"])}
    ba = out["Binary Addition"]
    assert ba["topic"] == "Binary" and ba["description"] == "a longer description"
    assert ba["chapter_notes"] == "a. b." and ba["prerequisites"] == ["Bits", "Carry"]
    assert out["Octal"]["topic"] == "Binary"  # unmatched topic falls back, concept is not dropped


# ── the diff ─────────────────────────────────────────────────────────────────

def test_diff_links_existing_concept_and_records_empty_chapter_context():
    existing_nodes = [{"name": "Boolean Variable", "description": "a variable that is true or false"}]
    existing_contexts = [{"concept_name": "Boolean Variable", "chapter_number": 1, "summary": "Introduced as a bit.", "adds_nothing": False}]
    cands = {
        2: [cand("Boolean Variables", "Laws", notes="Used as operands of AND/OR."),
            cand("De Morgan's Laws", "Simplification", notes="Complement of AND is OR of complements.", prereqs=["Boolean Variables"])],
        3: [cand("Boolean Variable", "Basic Gates", notes="Same as before.")],
    }

    def delta(items):
        # chapter 2 adds something, chapter 3 adds nothing
        return {i["id"]: ("" if i["chapter_notes"] == "Same as before." else "Operands of AND/OR.") for i in items}

    diff = build_hierarchy_diff(OUTLINE, cands, existing_nodes, existing_contexts,
                                embed=make_embed({}), judge=no_judge, delta=delta)

    assert [c.name for c in diff.concepts] == ["De Morgan's Laws"]          # nothing duplicated
    assert diff.matched_existing_count == 2 and diff.new_concept_count == 1
    assert diff.concepts[0].prerequisites == ["Boolean Variable"]           # repointed to the existing node

    links = {(l.chapter_number, l.topic_name, l.concept_name) for l in diff.topic_links}
    assert links == {(2, "Laws", "Boolean Variable"), (2, "Simplification", "De Morgan's Laws"),
                     (3, "Basic Gates", "Boolean Variable")}

    ctx = {(c.concept_name, c.chapter_number): c for c in diff.chapter_contexts}
    assert ctx[("Boolean Variable", 2)].summary == "Operands of AND/OR." and not ctx[("Boolean Variable", 2)].adds_nothing
    assert ctx[("Boolean Variable", 3)].summary == "" and ctx[("Boolean Variable", 3)].adds_nothing   # empty but present
    assert ctx[("De Morgan's Laws", 2)].summary.startswith("Complement") and not ctx[("De Morgan's Laws", 2)].linked_existing

    # whole outline is carried, including a chapter nobody uploaded
    assert [c.number for c in diff.chapters] == [1, 2, 3]
    assert not any(l.chapter_number == 1 for l in diff.topic_links)


def test_diff_second_chapter_links_to_concept_created_earlier_in_same_run():
    cands = {
        1: [cand("Binary Number", "Binary", notes="Base-2 positional.")],
        2: [cand("Binary Numbers", "Laws", notes="Values of 0 and 1 for variables.")],
    }
    seen = {}

    def delta(items):
        seen["known"] = items[0]["known"]
        return {items[0]["id"]: "Used as truth values."}

    diff = build_hierarchy_diff(OUTLINE, cands, [], [], embed=make_embed({}), judge=no_judge, delta=delta)
    assert [c.name for c in diff.concepts] == ["Binary Number"]
    assert "Base-2 positional." in seen["known"]     # chapter 1's context counts as already known
    ctx = {(c.concept_name, c.chapter_number): c for c in diff.chapter_contexts}
    assert ctx[("Binary Number", 1)].linked_existing is False
    assert ctx[("Binary Number", 2)].linked_existing is True and ctx[("Binary Number", 2)].summary == "Used as truth values."


def test_delta_failure_keeps_full_notes_and_no_notes_means_empty_context():
    existing = [{"name": "Gate", "description": "d"}]

    def delta(items):
        raise RuntimeError("model down")

    cands = {3: [cand("Gate", "Basic Gates", notes="Chapter 3 detail."), cand("Gates", "Basic Gates", notes="")]}
    diff = build_hierarchy_diff(OUTLINE, cands, existing, [], embed=make_embed({}), judge=no_judge, delta=delta)
    ctx = {c.concept_name: c for c in diff.chapter_contexts}
    assert len(ctx) == 1
    assert ctx["Gate"].summary == "Chapter 3 detail."
