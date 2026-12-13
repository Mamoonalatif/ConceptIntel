"""Extra upload types extract to useful text, are accepted by content sniffing, and code keeps its indentation."""
import pytest

from app.rag.validation import validate_file_content
from app.upload.services import extract_text_from_file


def _extract(tmp_path, name, content):
    p = tmp_path / name
    p.write_bytes(content if isinstance(content, bytes) else content.encode())
    return extract_text_from_file(p, p.suffix[1:])[0]


def test_csv_becomes_header_value_lines(tmp_path):
    assert _extract(tmp_path, "a.csv", "name,score\nAda,91\n") == "name: Ada; score: 91"


def test_html_drops_scripts_and_styles(tmp_path):
    out = _extract(tmp_path, "p.html", "<style>x{}</style><h1>Hello</h1><script>alert(1)</script><p>World</p>")
    assert out == "Hello\nWorld"


def test_code_keeps_indentation(tmp_path):
    src = "def add(a, b):\n    if a:\n        return a + b\n"
    assert _extract(tmp_path, "s.py", src) == src


def test_xlsx_reads_every_sheet(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Marks"
    ws.append(["student", "mark"])
    ws.append(["Ada", 91])
    wb.save(tmp_path / "b.xlsx")
    out = extract_text_from_file(tmp_path / "b.xlsx", "xlsx")[0]
    assert "Sheet: Marks" in out and "student: Ada; mark: 91" in out


@pytest.mark.parametrize("ext,content", [(".md", b"# Notes\nhello"), (".csv", b"a,b\n1,2\n"), (".py", b"print(1)\n")])
def test_text_like_files_pass_content_sniffing(ext, content):
    validate_file_content(content, ext)  # must not raise


def test_pptx_reads_tables_notes_and_grouped_text(tmp_path):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[5])
    s1.shapes.title.text = "Complexity"
    t = s1.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(5), Inches(1)).table
    for r, row in enumerate([("Operation", "Average"), ("Search", "O(log n)")]):
        for c, v in enumerate(row):
            t.cell(r, c).text = v
    s1.notes_slide.notes_text_frame.text = "NOTE-MARKER unbalanced trees degrade"
    s2 = prs.slides.add_slide(prs.slide_layouts[6])
    g = s2.shapes.add_group_shape()
    g.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text_frame.text = "GROUP-MARKER inorder"
    prs.save(tmp_path / "d.pptx")
    out = extract_text_from_file(tmp_path / "d.pptx", "pptx")[0]
    assert "Search | O(log n)" in out and "NOTE-MARKER" in out and "GROUP-MARKER" in out


def test_docx_reads_tables(tmp_path):
    import docx
    d = docx.Document()
    d.add_paragraph("Intro paragraph")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text, t.cell(1, 0).text, t.cell(1, 1).text = "Op", "Cost", "Push", "O(1)"
    d.save(tmp_path / "t.docx")
    out = extract_text_from_file(tmp_path / "t.docx", "docx")[0]
    assert "Push | O(1)" in out
