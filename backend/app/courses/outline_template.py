"""Builds a blank-but-prefilled course outline (.docx) in the layout Pakistani
universities use to document a course for HEC / NCEAC / PEC accreditation.

The sections follow that standard outline: course information, description,
Course Learning Outcomes (each with a Bloom's taxonomy level and the Programme
Learning Outcome it supports), a weekly lecture plan, the assessment scheme mapped
back to CLOs, grading policy, and textbooks / references.

It doubles as an input format: ConceptIntel's outline parsing (CLO extraction and
the week-by-week schedule) reads exactly these headings, so a teacher who fills in
this template and uploads it as the course outline gets cleaner CLOs and a cleaner
schedule than from a free-form syllabus.
"""
import io
from typing import Optional

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor

from app.assignments.docx_builder import _heading, _set_cell

HEADER_FILL = "D9E2F3"
WEEKS = 16
CLO_ROWS = 5

BLOOM_LEGEND = (
    "Bloom's taxonomy level: Cognitive C1 Remember, C2 Understand, C3 Apply, C4 Analyze, "
    "C5 Evaluate, C6 Create. Psychomotor P1-P5 and Affective A1-A5 where the outcome is a skill or attitude."
)


def _placeholder(text: str) -> str:
    return f"[{text}]"


def _table(doc: Document, headers, widths=None):
    """A bordered table whose first row is a shaded header."""
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for i, h in enumerate(headers):
        _set_cell(table.rows[0].cells[i], h, bold=True, fill=HEADER_FILL, center=True)
    if widths:
        for row in table.rows:
            for i, w in enumerate(widths):
                row.cells[i].width = Pt(w)
    return table


def _add_row(table, values, bold_first: bool = False) -> None:
    cells = table.add_row().cells
    for i, v in enumerate(values):
        _set_cell(cells[i], v, bold=(bold_first and i == 0))


def _note(doc: Document, text: str) -> None:
    para = doc.add_paragraph()
    run = para.add_run(text)
    run.italic = True
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x59, 0x59, 0x59)


def build_hec_outline_template(
    course_name: Optional[str] = None,
    course_code: Optional[str] = None,
    semester: Optional[str] = None,
    instructor: Optional[str] = None,
    program_name: Optional[str] = None,
    prerequisite: Optional[str] = None,
) -> bytes:
    """Returns the .docx bytes. Anything known about the course is pre-filled; the
    rest is left as a [bracketed] placeholder for the teacher to complete."""
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10)

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run(_placeholder("University Name"))
    run.bold = True
    run.font.size = Pt(14)
    dept = doc.add_paragraph()
    dept.alignment = WD_ALIGN_PARAGRAPH.CENTER
    dept.add_run(_placeholder("Department of ...") + "  |  " + (program_name or _placeholder("Degree Programme"))).font.size = Pt(10)
    heading = doc.add_paragraph()
    heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
    hr = heading.add_run("COURSE OUTLINE")
    hr.bold = True
    hr.font.size = Pt(16)
    hr.font.color.rgb = RGBColor(0x1F, 0x3A, 0x5F)

    # 1. Course information
    _heading(doc, "1. Course Information")
    info = doc.add_table(rows=0, cols=4)
    info.style = "Table Grid"
    rows = [
        ("Course Title", course_name or _placeholder("Course title"), "Course Code", course_code or _placeholder("e.g. CS-201")),
        ("Credit Hours", _placeholder("e.g. 3 (2+1)"), "Semester / Year", semester or _placeholder("e.g. Fall 2026")),
        ("Pre-requisite(s)", prerequisite or _placeholder("None / course code and title"), "Programme", program_name or _placeholder("Degree programme")),
        ("Instructor", instructor or _placeholder("Name"), "Contact / Office Hours", _placeholder("email, office, hours")),
    ]
    for a, b, c, d in rows:
        cells = info.add_row().cells
        _set_cell(cells[0], a, bold=True, fill=HEADER_FILL)
        _set_cell(cells[1], b)
        _set_cell(cells[2], c, bold=True, fill=HEADER_FILL)
        _set_cell(cells[3], d)

    # 2. Description
    _heading(doc, "2. Course Description")
    doc.add_paragraph(_placeholder("Two to four sentences: what the course covers, its place in the degree, and what students can do afterwards."))

    # 3. CLOs
    _heading(doc, "3. Course Learning Outcomes (CLOs)")
    doc.add_paragraph("On successful completion of this course, students will be able to:")
    clo = _table(doc, ["CLO", "Statement (starts with an action verb)", "Bloom's Level", "Mapped PLO"], widths=[45, 290, 70, 70])
    for i in range(1, CLO_ROWS + 1):
        _add_row(clo, [f"CLO{i}", _placeholder("Explain / Apply / Design / Evaluate ..."), _placeholder("e.g. C3"), _placeholder(f"PLO{i}")], bold_first=True)
    _note(doc, BLOOM_LEGEND)
    _note(doc, "Keep each CLO to one measurable outcome. PLO numbers come from your degree programme's PLO list (PEC / NCEAC / HEC).")

    # 4. Weekly plan
    _heading(doc, "4. Weekly Lecture Plan")
    plan = _table(doc, ["Week", "Topics", "Reading / Reference", "CLO(s)"], widths=[40, 250, 110, 60])
    for w in range(1, WEEKS + 1):
        topic = _placeholder("Topics covered this week")
        if w == WEEKS // 2:
            topic = "Mid-Term Examination  " + _placeholder("or revision + topics")
        if w == WEEKS:
            topic = "Revision / Final Examination  " + _placeholder("plus any remaining topics")
        _add_row(plan, [f"Week {w}", topic, _placeholder("Chapter / pages"), _placeholder("CLO1")], bold_first=True)
    _note(doc, "List topics as short phrases separated by commas - each becomes a concept candidate and a schedule entry in ConceptIntel.")

    # 5. Assessment
    _heading(doc, "5. Assessment Scheme")
    assess = _table(doc, ["Assessment", "Weightage (%)", "CLOs Assessed", "Notes"], widths=[130, 80, 100, 150])
    for name, pct in [("Quizzes", "10"), ("Assignments", "10"), ("Project / Lab work", "10"), ("Mid-Term Examination", "30"), ("Final Examination", "40")]:
        _add_row(assess, [name, pct, _placeholder("CLO1, CLO2"), _placeholder("number / format")], bold_first=True)
    _add_row(assess, ["Total", "100", "", ""], bold_first=True)
    _note(doc, "Adjust the weightages to your department's policy; they must add up to 100.")

    # 6. Grading and policies
    _heading(doc, "6. Grading Policy")
    doc.add_paragraph(_placeholder("Grading scheme (absolute or relative) and the letter-grade scale, as per university policy."))
    _heading(doc, "7. Attendance and Academic Integrity")
    doc.add_paragraph(_placeholder("Minimum attendance requirement, late-submission rule, and the plagiarism / academic-misconduct policy."))

    # 8. References
    _heading(doc, "8. Textbooks and Reference Material")
    doc.add_paragraph("Textbook(s):")
    doc.add_paragraph(_placeholder("Author, Title, Edition, Publisher, Year"), style="List Number")
    doc.add_paragraph("Reference books / online resources:")
    doc.add_paragraph(_placeholder("Author, Title, Edition, Publisher, Year / URL"), style="List Number")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
