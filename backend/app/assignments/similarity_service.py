"""Similar-assignment (plagiarism) detection between student submissions.

Every submission's text is extracted once and cached on AssignmentSubmission.
extracted_text. Two submissions are compared by the overlap of their word 4-gram
"shingles" - copied passages share long runs of identical words, while independently
written answers on the same topic mostly do not. Shingles that also appear in the
assignment brief itself are ignored, so students quoting the question back are not
flagged. The result per submission is a short list of its closest matches (other
students in the same assignment and in other assignments of the same course), stored
as JSON on AssignmentSubmission.similarity_json for the teacher to review.

Pure Python (no extra dependencies) and deterministic - a similarity flag must be
explainable and repeatable, so no AI call is involved.
"""
import json
import logging
import re
from datetime import datetime
from typing import Dict, List, Set

from sqlalchemy.orm import Session

from app.database.models import Assignment, AssignmentSubmission, Course, ContentChunk, UploadedFile

logger = logging.getLogger("conceptintel.similarity")

SHINGLE_SIZE = 4            # words per shingle
MIN_TOKENS = 40             # texts shorter than this are too short to compare meaningfully
REPORT_THRESHOLD = 0.30     # matches below this overlap are not shown to the teacher
HIGH_THRESHOLD = 0.70       # "high" = very likely copied
MEDIUM_THRESHOLD = 0.45     # "medium" = substantial shared wording, worth a look
MAX_MATCHES = 3

_WORD_RE = re.compile(r"[a-z0-9']+")


def _tokens(text: str) -> List[str]:
    """Lower-cased word tokens; punctuation/whitespace/formatting noise is dropped."""
    return _WORD_RE.findall((text or "").lower())


def _shingles(tokens: List[str]) -> Set[str]:
    """The set of overlapping SHINGLE_SIZE-word windows of a token list."""
    if len(tokens) < SHINGLE_SIZE:
        return set()
    return {" ".join(tokens[i:i + SHINGLE_SIZE]) for i in range(len(tokens) - SHINGLE_SIZE + 1)}


def overlap_score(a: Set[str], b: Set[str]) -> float:
    """Overlap coefficient |A∩B| / min(|A|,|B|): how much of the SMALLER text is found
    in the other, so a short copied answer inside a long document is still caught."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def classify(score: float) -> str:
    """Maps a 0-1 overlap to a human label used by the UI badge."""
    if score >= HIGH_THRESHOLD:
        return "high"
    if score >= MEDIUM_THRESHOLD:
        return "medium"
    return "low"


MATERIAL_THRESHOLD = 0.30   # share of the submission's wording that appears verbatim in one course file


def material_shingles(db: Session, course_id: int) -> Dict[str, Set[str]]:
    """The word 4-grams of each uploaded course file (from its stored text chunks), keyed by file name."""
    rows = (
        db.query(UploadedFile.filename, ContentChunk.text)
        .join(UploadedFile, UploadedFile.id == ContentChunk.file_id)
        .filter(ContentChunk.course_id == course_id)
        .all()
    )
    out: Dict[str, Set[str]] = {}
    for name, text in rows:
        out.setdefault(name, set()).update(_shingles(_tokens(text)))
    return out


def material_report(shingles: Set[str], material: Dict[str, Set[str]]) -> Dict:
    """How much of the submission's own wording appears word-for-word in each course file (containment, 0-1).
    Copying from the lecture material is a weaker signal than copying a classmate, so it is reported apart."""
    found = []
    if shingles:
        for name, m in material.items():
            score = len(shingles & m) / len(shingles)
            if score >= MATERIAL_THRESHOLD:
                found.append({"file_name": name, "score": round(score, 3)})
    found.sort(key=lambda x: -x["score"])
    found = found[:MAX_MATCHES]
    top = found[0]["score"] if found else 0.0
    return {"level": classify(top) if found else "none", "max_score": top, "matches": found}


# Phrases that language models overuse and students rarely type; a signal, never proof.
_AI_PHRASES = (
    "delve", "it is important to note", "it's important to note", "in conclusion", "in summary", "furthermore", "moreover",
    "plays a crucial role", "a testament to", "rich tapestry", "ever-evolving", "in today's", "navigate the", "multifaceted",
    "underscores", "leverage", "seamlessly", "robust", "comprehensive understanding", "foster", "pivotal", "as an ai",
)


def ai_style_report(text: str) -> Dict:
    """A free, local check for AI-like writing style: stock phrases and unusually even sentence lengths. No AI call.
    It cannot prove anything - careful human writing can trigger it and edited AI text can pass - so it only says
    'indicators found' and lists them for the teacher to weigh."""
    toks = _tokens(text)
    if len(toks) < 120:
        return {"level": "none", "signals": [], "note": "Too little text to judge style."}
    low = (text or "").lower()
    hits = sorted({p for p in _AI_PHRASES if p in low})
    sentences = [len(_tokens(s)) for s in re.split(r"[.!?]+\s", text or "") if len(_tokens(s)) >= 4]
    signals = []
    if len(hits) >= 3:
        signals.append(f"Uses several stock phrases: {', '.join(hits[:5])}")
    if len(sentences) >= 8:
        mean = sum(sentences) / len(sentences)
        spread = (sum((n - mean) ** 2 for n in sentences) / len(sentences)) ** 0.5
        if mean >= 14 and spread / mean < 0.30:
            signals.append("Sentences are all a very similar length")
    contractions = len(re.findall(r"\b\w+'(?:t|s|re|ve|ll|d|m)\b", low))
    if len(toks) >= 250 and contractions == 0 and len(hits) >= 1:
        signals.append("Long, polished text with no contractions or casual wording")
    level = "medium" if len(signals) >= 2 else "low" if signals else "none"
    return {"level": level, "signals": signals}


def extract_and_cache_text(db: Session, submission: AssignmentSubmission) -> str:
    """Returns the submission's plain text, extracting (and caching) it on first use."""
    if submission.extracted_text:
        return submission.extracted_text
    # Imported here: grading_service pulls in the OpenRouter client, which is heavy and
    # unnecessary unless text actually has to be extracted.
    from app.assignments import grading_service
    try:
        text = grading_service.get_submission_text(submission)
    except Exception as e:
        logger.warning("Could not extract text for submission %s: %s", submission.id, e)
        return ""
    submission.extracted_text = text
    db.commit()
    return text


def refresh_similarity(db: Session, assignment_id: int) -> int:
    """Recomputes similarity for every submission of one assignment (a new
    submission changes everyone else's matches too) and stores the report on each.
    Returns the number of submissions that were compared."""
    assignment = db.query(Assignment).filter(Assignment.id == assignment_id).first()
    if not assignment:
        return 0

    brief_shingles = _shingles(_tokens(f"{assignment.title}. {assignment.description or ''}"))

    this_subs: List[AssignmentSubmission] = list(assignment.submissions)
    # Comparison pool: same assignment + other assignments in the same course.
    course = db.query(Course).filter(Course.id == assignment.course_id).first()
    sibling_ids = [assignment.course_id]
    if course and course.catalog_id:  # other sections and earlier terms of the same subject count as past submissions
        sibling_ids = [c.id for c in db.query(Course.id).filter(Course.catalog_id == course.catalog_id).all()]
    other_subs: List[AssignmentSubmission] = (
        db.query(AssignmentSubmission)
        .join(Assignment, Assignment.id == AssignmentSubmission.assignment_id)
        .filter(Assignment.course_id.in_(sibling_ids), Assignment.id != assignment_id)
        .all()
    )
    material = material_shingles(db, assignment.course_id)

    pool: Dict[int, Dict] = {}
    for sub in this_subs + other_subs:
        text = extract_and_cache_text(db, sub)
        toks = _tokens(text)
        if len(toks) < MIN_TOKENS:
            continue
        pool[sub.id] = {
            "sub": sub,
            "shingles": _shingles(toks) - brief_shingles,
            "other_course": sub.assignment_id != assignment_id and sub.assignment.course_id != assignment.course_id,
        }

    names = {}
    for entry in pool.values():
        s = entry["sub"]
        names[s.id] = s.student.full_name if s.student else f"Student {s.student_id}"

    compared = 0
    now = datetime.utcnow().isoformat()
    for sub in this_subs:
        me = pool.get(sub.id)
        if me is None:
            sub.similarity_json = json.dumps({
                "checked_at": now, "level": "none", "max_score": 0.0, "matches": [],
                "note": "Too little text to compare.",
            })
            continue
        compared += 1
        matches = []
        for other_id, other in pool.items():
            o = other["sub"]
            if other_id == sub.id or o.student_id == sub.student_id:
                continue
            score = overlap_score(me["shingles"], other["shingles"])
            if score >= REPORT_THRESHOLD:
                matches.append({
                    "submission_id": o.id,
                    "student_id": o.student_id,
                    "student_name": None if other["other_course"] else names.get(o.id),
                    "other_course": other["other_course"],
                    "assignment_id": o.assignment_id,
                    "same_assignment": o.assignment_id == assignment_id,
                    "score": round(score, 3),
                })
        matches.sort(key=lambda m: -m["score"])
        matches = matches[:MAX_MATCHES]
        top = matches[0]["score"] if matches else 0.0
        try:
            kept_web = json.loads(sub.similarity_json or "{}").get("web")
        except ValueError:
            kept_web = None
        sub.similarity_json = json.dumps({
            "web": kept_web,
            "checked_at": now, "level": classify(top) if matches else "none",
            "max_score": top, "matches": matches,
            "material": material_report(me["shingles"], material),
            "ai_style": ai_style_report(sub.extracted_text or ""),
        })
    db.commit()
    return compared


def refresh_similarity_background(assignment_id: int) -> None:
    """Thread entry point: opens its own DB session (the request's is closed by the
    time this runs) and never raises - a similarity check must not break a submit."""
    from app.database.connection import SessionLocal
    db = SessionLocal()
    try:
        refresh_similarity(db, assignment_id)
    except Exception as e:
        logger.warning("Background similarity check failed for assignment %s: %s", assignment_id, e)
    finally:
        db.close()
