"""Word (.docx) export of a lecture-notes document (python-docx)."""
import io
from typing import Any, Dict

from docx import Document
from docx.shared import Pt


def build_lecture_notes_docx(title: str, topic: str, week_label: str, content: Dict[str, Any],
                             course_name: str, course_code: str, teacher_name: str) -> bytes:
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)

    doc.add_heading(title or f"Lecture Notes: {topic}", level=0)
    meta = doc.add_paragraph()
    meta.add_run("Course: ").bold = True
    meta.add_run(f"{course_name}{f' ({course_code})' if course_code else ''}")
    meta.add_run("\nTopic: ").bold = True
    meta.add_run(topic)
    if week_label:
        meta.add_run("\nWeek: ").bold = True
        meta.add_run(week_label)
    if teacher_name:
        meta.add_run("\nInstructor: ").bold = True
        meta.add_run(teacher_name)

    doc.add_heading("Key points", level=1)
    for point in content.get("key_points", []):
        doc.add_paragraph(point, style="List Bullet")

    clo_codes = content.get("clo_codes") or []
    doc.add_heading("Course learning outcomes covered", level=1)
    doc.add_paragraph(", ".join(clo_codes) if clo_codes else "None specified.")

    activity = content.get("activity") or {}
    doc.add_heading("Suggested in-class activity", level=1)
    if activity:
        p = doc.add_paragraph()
        p.add_run(activity.get("title", "Activity")).bold = True
        if activity.get("duration_minutes"):
            p.add_run(f"  ({activity['duration_minutes']} min)")
        doc.add_paragraph(activity.get("description", ""))

    doc.add_heading("Questions to ask students", level=1)
    for q in content.get("questions", []):
        doc.add_paragraph(q, style="List Number")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
