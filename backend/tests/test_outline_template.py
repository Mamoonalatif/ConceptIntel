# The HEC-style outline template builds a valid .docx with the standard sections.
import io

from docx import Document

from app.courses.outline_template import build_hec_outline_template


def _text(doc):
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            parts.extend(c.text for c in row.cells)
    return "\n".join(parts)


def test_template_has_standard_sections_and_prefill():
    data = build_hec_outline_template(
        course_name="Digital Logic Design", course_code="DLD201", semester="Fall 2026",
        instructor="Dr. Test", program_name="BS Computer Science", prerequisite="PHY101 - Applied Physics",
    )
    doc = Document(io.BytesIO(data))
    text = _text(doc)
    for heading in ("COURSE OUTLINE", "COURSE LEARNING OUTCOMES", "WEEKLY LECTURE PLAN", "ASSESSMENT SCHEME"):
        assert heading in text.upper()
    for filled in ("Digital Logic Design", "DLD201", "Fall 2026", "PHY101 - Applied Physics"):
        assert filled in text
    assert "Week 16" in text and "CLO5" in text and "Mapped PLO" in text


def test_template_builds_with_no_course_info():
    doc = Document(io.BytesIO(build_hec_outline_template()))
    assert "[Course title]" in _text(doc)
