"""Response builders shared by the assignments route modules (no endpoints).

- _student_facing_submission / _concept_feedback - a student's own view of their
  submission (grade hidden until approved).
- _submission_to_response / _submission_misconceptions - the teacher's full view.
- _submission_status - roster standing (Missing/Assigned/Submitted/Late/Graded).
- _to_response - AssignmentResponse shaped for the requesting user's role.
"""
import json
from typing import Optional

from sqlalchemy.orm import Session

from app.database.models import Assignment, AssignmentSubmission, Course, User
from app.assignments.schemas import AssignmentResponse, SubmissionSummary, SubmissionResponse
from app.assignments.routes._common import _is_past_due, _active_student_ids


def _student_facing_submission(sub: AssignmentSubmission) -> SubmissionSummary:
    """A student's own view of their submission - grade/feedback are nulled out
    unless a teacher has actually approved the grade (grade_status="Approved").
    Without this, an AI grade sitting in "PendingReview" (not yet reviewed) would
    be visible to the student the instant grade_submission ran, defeating the
    entire point of the review gate."""
    is_approved = sub.grade_status == "Approved"
    return SubmissionSummary(
        id=sub.id, file_filename=sub.file_filename, text_body=sub.text_body, submitted_at=sub.submitted_at, is_late=sub.is_late,
        grade=sub.grade if is_approved else None,
        feedback=sub.feedback if is_approved else None,
        grade_status=sub.grade_status,
        misconceptions=(json.loads(sub.misconceptions_json) if (is_approved and sub.misconceptions_json) else None),
        rubric_scores=(json.loads(sub.rubric_scores_json) if (is_approved and sub.rubric_scores_json) else None),
        concept_feedback=_concept_feedback(sub) if is_approved else None,
    )


_GENERIC_TITLES = ("recap", "check your understanding", "roadmap", "overview", "summary", "agenda")  # slides that list everything
_STOP = {"the", "a", "an", "of", "to", "for", "and", "in", "on", "with", "is", "are", "use", "using"}


def _words(text: str) -> set[str]:
    """Lower-case key words of a phrase, light-stemmed (trailing 's'), without filler words."""
    import re
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9+#]+", (text or "").lower()) if w not in _STOP and len(w) > 1}


def _best_slide(slides: list, name: str) -> Optional[int]:
    """The most specific slide for a concept: its name in a slide TITLE beats a title that holds most of its key words,
    which beats the name inside bullets (an overview slide that merely lists it); ties go to the more focused slide."""
    want = _words(name)
    best, best_key = None, (0, 0, 0)
    for i, s in enumerate(slides):
        title = (s.get("title") or "").lower()
        bullets = " ".join(s.get("bullets") or []).lower()
        if name in title:
            tier = 3
        elif len(want) >= 2 and len(want & _words(title)) / len(want) >= 0.75:
            tier = 2
        elif name in bullets and not any(g in title for g in _GENERIC_TITLES):
            tier = 1
        else:
            continue
        key = (tier, -len(s.get("bullets") or []), -i)
        if key > best_key:
            best, best_key = i, key
    return best if best is not None else _best_slide_for_words(slides, name)


def _best_slide_for_words(slides: list, concept_name: str) -> Optional[int]:
    """Index of the slide whose title+bullets contain most of the concept's key words (at least two, and at least 75%)."""
    want = _words(concept_name)
    if len(want) < 2:
        return None
    best, best_score = None, 0.0
    for i, s in enumerate(slides):
        if any(g in (s.get("title") or "").lower() for g in _GENERIC_TITLES):
            continue
        title = _words(s.get("title") or "")
        have = title | _words(" ".join(s.get("bullets") or []))
        hit = len(want & have)
        score = (hit + 0.5 * len(want & title)) / len(want)
        if hit >= 2 and hit / len(want) >= 0.75 and score > best_score:
            best, best_score = i, score
    return best


def _concept_feedback(sub: AssignmentSubmission) -> list[dict]:
    """Per-concept result of THIS submission, for the student's feedback panel.

    Built from the MasteryEvidence rows written when the grade was approved. Each concept
    is flagged `weak` against the same threshold the revision plan uses, and carries the
    teacher-approved study material for it so the panel can say what to revise. Weakest
    first, so the 'work on this' concepts lead."""
    from sqlalchemy.orm import object_session
    from app.database.models import MasteryEvidence, GeneratedContent
    from app.adaptive_engine.service import WEAK_MASTERY_THRESHOLD

    db = object_session(sub)
    if db is None:
        return []
    rows = db.query(MasteryEvidence).filter(
        MasteryEvidence.source_type == "assignment", MasteryEvidence.source_id == sub.id,
    ).all()
    if not rows:
        return []
    ids = {r.concept_node_id for r in rows}
    course_id = rows[0].course_id
    materials: dict[str, list[dict]] = {}
    for item in db.query(GeneratedContent).filter(
        GeneratedContent.course_id == course_id,
        GeneratedContent.status == "Approved",
        GeneratedContent.concept_node_id.in_(ids),
    ).all():
        materials.setdefault(item.concept_node_id, []).append(
            {"content_id": item.id, "content_type": item.content_type, "title": item.title}
        )
    # The exact slide: any approved deck (a topic's own deck or a merged day deck) whose slides mention the concept gets a
    # deep link to that slide, even when the deck is filed under a different concept.
    names = {r.concept_node_id: (r.concept_name or "").strip().lower() for r in rows if r.concept_name}
    for deck in db.query(GeneratedContent).filter(
        GeneratedContent.course_id == course_id, GeneratedContent.status == "Approved", GeneratedContent.content_type == "slides",
    ).all():
        try:
            slides = json.loads(deck.payload_json or "{}").get("slides") or []
        except ValueError:
            continue
        for cid, name in names.items():
            if not name:
                continue
            at = _best_slide(slides, name)
            if at is None:
                continue
            entries = materials.setdefault(cid, [])
            mine = next((m for m in entries if m["content_id"] == deck.id), None)
            if mine:
                mine["slide"] = at + 1
            else:
                entries.append({"content_id": deck.id, "content_type": "slides", "title": deck.title, "slide": at + 1})
    # When the concept is taught (week), so a student can tell "not published yet" from "not in the course".
    taught_in: dict[str, str] = {}
    try:
        from app.database.models import CourseSchedule
        sched = db.query(CourseSchedule).filter(CourseSchedule.course_id == course_id).first()
        for sess in (sched.sessions if sched else []):
            tops = {str(t).strip().lower() for t in json.loads(sess.topics_json or "[]")}
            for cid, name in names.items():
                if name in tops and cid not in taught_in:
                    taught_in[cid] = sess.week_label or ""
    except Exception:
        taught_in = {}
    # Where the course's uploaded lectures cover each WEAK concept ("Review in lecture: ...").
    sources: dict[str, list[dict]] = {}
    try:
        from app.rag.sources import find_concept_sources
        course = db.query(Course).filter(Course.id == course_id).first()
        weak_pairs = [(r.concept_node_id, r.concept_name) for r in rows if r.score < WEAK_MASTERY_THRESHOLD]
        if course and weak_pairs:
            sources = find_concept_sources(db, course, weak_pairs)
    except Exception:
        sources = {}
    out = [
        {
            "concept_node_id": r.concept_node_id, "concept_name": r.concept_name,
            "score": round(r.score), "weak": r.score < WEAK_MASTERY_THRESHOLD,
            "materials": materials.get(r.concept_node_id, []),
            "sources": sources.get(r.concept_node_id, []),
            "taught_in": taught_in.get(r.concept_node_id),
        }
        for r in rows
    ]
    out.sort(key=lambda c: c["score"])
    return out


def _submission_status(sub: Optional[AssignmentSubmission], assignment: Assignment) -> str:
    """Missing / Assigned (nothing handed in yet, after/before the deadline) or
    Submitted / Late / Graded. Graded means the grade was approved and returned."""
    if sub is None:
        return "Missing" if _is_past_due(assignment) else "Assigned"
    if sub.grade_status == "Approved":
        return "Graded"
    return "Late" if sub.is_late else "Submitted"


def _to_response(a: Assignment, current_user: User, is_oversight: bool, db: Optional[Session] = None) -> AssignmentResponse:
    """Build AssignmentResponse; students get their own submission, staff get the submission count."""
    my_submission = None
    submission_count = None

    if current_user.role.lower() == "student":
        sub = next((s for s in a.submissions if s.student_id == current_user.id), None)
        if sub:
            my_submission = _student_facing_submission(sub)
    counts: dict = {}
    if is_oversight or a.teacher_id == current_user.id:
        submission_count = len(a.submissions)
        if db is not None:
            enrolled = set(_active_student_ids(db, a.course_id))
            submitted_ids = {s.student_id for s in a.submissions}
            counts = dict(
                enrolled_count=len(enrolled),
                missing_count=len(enrolled - submitted_ids) if _is_past_due(a) else 0,
                late_count=sum(1 for s in a.submissions if s.is_late),
                to_review_count=sum(1 for s in a.submissions if s.grade_status != "Approved"),
                graded_count=sum(1 for s in a.submissions if s.grade_status == "Approved"),
            )

    return AssignmentResponse(
        id=a.id, course_id=a.course_id, teacher_id=a.teacher_id,
        teacher_name=a.teacher.full_name if a.teacher else None,
        title=a.title, description=a.description, due_date=a.due_date, points=a.points,
        attachment_filename=a.attachment_filename,
        created_at=a.created_at, updated_at=a.updated_at,
        concept_node_id=a.concept_node_id, concept_name=a.concept_name,
        my_submission=my_submission, submission_count=submission_count, **counts,
    )


def _submission_to_response(s: AssignmentSubmission) -> SubmissionResponse:
    """Teacher-facing view of one submission - unlike _student_facing_submission,
    this always shows the real grade/feedback/status, approved or not, since the
    teacher IS the reviewer the gate exists for."""
    return SubmissionResponse(
        id=s.id, assignment_id=s.assignment_id, student_id=s.student_id,
        student_name=s.student.full_name if s.student else None,
        student_email=s.student.email if s.student else None,
        file_filename=s.file_filename, text_body=s.text_body, submitted_at=s.submitted_at, is_late=s.is_late,
        grade=s.grade, feedback=s.feedback,
        rubric_scores=json.loads(s.rubric_scores_json) if s.rubric_scores_json else None,
        grade_status=s.grade_status,
        similarity=json.loads(s.similarity_json) if s.similarity_json else None,
        misconceptions=_submission_misconceptions(s),
        viva=json.loads(s.viva_json) if s.viva_json else None,
    )


def _submission_misconceptions(s: AssignmentSubmission) -> Optional[list]:
    """Misconceptions for the teacher view: the approved list if the grade is approved,
    otherwise whatever the still-pending AI draft found."""
    if s.misconceptions_json:
        return json.loads(s.misconceptions_json)
    if s.pending_result_json:
        return json.loads(s.pending_result_json).get("misconceptions") or None
    return None
