"""Day grouping and merging of already-generated material. Pure logic, no AI calls and no tokens spent.

A day is a slice of one schedule week: the week's topics are split, in schedule order, across the course's lectures per week
(Day 1, Day 2, ...). Merging joins the slides (or lecture notes) of a day's topics into one item, in that same order, without
rewriting any of the content."""
import json
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.database.models import CourseSchedule, GeneratedContent, LectureNote

MAX_NOTE_MINUTES = 60


def schedule_days(db: Session, course_id: int, per_week: int) -> List[Dict[str, Any]]:
    """[{key, heading, week_label, day, topics: [...]}] for the whole schedule, in teaching order."""
    schedule = db.query(CourseSchedule).filter(CourseSchedule.course_id == course_id).first()
    if not schedule:
        return []
    per_week = max(1, min(7, per_week or 2))
    days: List[Dict[str, Any]] = []
    for w, sess in enumerate(schedule.sessions):
        topics = [t.strip() for t in json.loads(sess.topics_json or "[]") if t and t.strip()]
        n = len(topics)
        buckets: Dict[int, List[str]] = {}
        for i, t in enumerate(topics):
            day = i + 1 if n <= per_week else (i * per_week) // n + 1
            buckets.setdefault(day, []).append(t)
        label = sess.week_label or f"Week {w + 1}"
        for day in sorted(buckets):
            days.append({"key": f"{w}-{day}", "heading": f"{label} · Day {day}", "week_label": label, "day": day, "topics": buckets[day]})
    return days


def _by_topic_order(rows: List[Any], topics: List[str], name_of) -> List[Any]:
    order = {t.lower(): i for i, t in enumerate(topics)}
    return sorted(rows, key=lambda r: (order.get(name_of(r).strip().lower(), 999), r.id))


def _cap(xs: List[Any], n: int) -> List[Any]:
    """The first n of a topic's items (n <= 0 means all of them)."""
    return list(xs)[:n] if n and n > 0 else list(xs)


def merge_slides(db: Session, course, teacher_id: int, heading: str, topics: List[str], decks: int = 1, per_topic: int = 0) -> List[int]:
    """One deck (or `decks` decks of near-equal length) from the day's slide decks. Slides are copied unchanged, one deck
    after the other. Returns the new item ids; the source decks are left as they are."""
    wanted = {t.lower() for t in topics}
    sources = [
        g for g in db.query(GeneratedContent).filter(GeneratedContent.course_id == course.id, GeneratedContent.content_type == "slides").all()
        if g.concept_name.strip().lower() in wanted and not json.loads(g.payload_json or "{}").get("merged_from")
    ]
    sources = _by_topic_order(sources, topics, lambda g: g.concept_name)
    slides: List[Dict[str, Any]] = []
    for g in sources:
        slides.extend(_cap(json.loads(g.payload_json or "{}").get("slides") or [], per_topic))
    if not slides:
        return []
    decks = max(1, min(decks, len(slides)))
    size, extra = divmod(len(slides), decks)
    ids, start = [], 0
    first = sources[0]
    for d in range(decks):
        end = start + size + (1 if d < extra else 0)
        item = GeneratedContent(
            course_id=course.id, catalog_id=course.catalog_id, concept_node_id=first.concept_node_id, concept_name=first.concept_name,
            content_type="slides", title=f"Slides: {heading}" + (f" (part {d + 1} of {decks})" if decks > 1 else ""),
            payload_json=json.dumps({"slides": slides[start:end], "merged_from": [g.id for g in sources]}),
            difficulty=first.difficulty or "Medium", grounded_excerpts=sum(g.grounded_excerpts or 0 for g in sources),
            language=first.language or "English", created_by_teacher_id=teacher_id, status="PendingReview",
        )
        db.add(item)
        db.flush()
        ids.append(item.id)
        start = end
    db.commit()
    return ids


def merge_notes(db: Session, course, teacher_id: int, heading: str, week_label: Optional[str], topics: List[str],
                max_minutes: int = MAX_NOTE_MINUTES, points_per_topic: int = 0, questions_per_topic: int = 0) -> Optional[int]:
    """One lecture note for the day: every key point and question is kept, in topic order. The activities are listed one after
    another and, if they add up to more than max_minutes, their minutes are scaled down so the whole lecture fits."""
    wanted = {t.lower() for t in topics}
    sources = [n for n in db.query(LectureNote).filter(LectureNote.course_id == course.id).all()
               if n.topic_name.strip().lower() in wanted]
    sources = _by_topic_order(sources, topics, lambda n: n.topic_name)
    if not sources:
        return None
    contents = [json.loads(n.content_json) for n in sources]
    points = [p for c in contents for p in _cap(c.get("key_points", []), points_per_topic)]
    questions = [q for c in contents for q in _cap(c.get("questions", []), questions_per_topic)]
    clos = list(dict.fromkeys(code for c in contents for code in c.get("clo_codes", [])))
    acts = [c.get("activity") or {} for c in contents]
    total = sum(int(a.get("duration_minutes") or 0) for a in acts)
    scale = min(1.0, max_minutes / total) if total else 1.0
    lines, used = [], 0
    for n, a in zip(sources, acts):
        minutes = max(1, int(round(int(a.get("duration_minutes") or 0) * scale))) if a else 0
        used += minutes
        lines.append(f"{n.topic_name} - {a.get('title', 'Activity')} ({minutes} min): {a.get('description', '')}")
    content = {
        "key_points": points, "clo_codes": clos, "questions": questions,
        "activity": {"title": f"Activities for {heading}", "description": "\n".join(f"{i + 1}. {l}" for i, l in enumerate(lines)),
                     "duration_minutes": used},
    }
    note = LectureNote(
        course_id=course.id, topic_name=heading, week_label=week_label, title=f"Lecture Notes: {heading}",
        content_json=json.dumps(content), grounded_excerpts=sum(n.grounded_excerpts or 0 for n in sources),
        generated_by_ai=True, status="PendingReview", created_by_teacher_id=teacher_id,
    )
    db.add(note)
    db.commit()
    return note.id


def _sources(db: Session, course, ctype: str, topics: List[str]) -> List[GeneratedContent]:
    wanted = {t.lower() for t in topics}
    rows = [
        g for g in db.query(GeneratedContent).filter(GeneratedContent.course_id == course.id, GeneratedContent.content_type == ctype).all()
        if g.concept_name.strip().lower() in wanted and not json.loads(g.payload_json or "{}").get("merged_from")
    ]
    return _by_topic_order(rows, topics, lambda g: g.concept_name)


def _new_item(db: Session, course, teacher_id: int, first, ctype: str, title: str, payload: Dict[str, Any], sources) -> int:
    item = GeneratedContent(
        course_id=course.id, catalog_id=course.catalog_id, concept_node_id=first.concept_node_id, concept_name=first.concept_name,
        content_type=ctype, title=title, payload_json=json.dumps({**payload, "merged_from": [g.id for g in sources]}),
        difficulty=first.difficulty or "Medium", grounded_excerpts=sum(g.grounded_excerpts or 0 for g in sources),
        language=first.language or "English", created_by_teacher_id=teacher_id, status="PendingReview",
    )
    db.add(item)
    db.commit()
    return item.id


def merge_flashcards(db: Session, course, teacher_id: int, heading: str, topics: List[str], per_topic: int = 0) -> Optional[int]:
    """One flashcard set for the day: every card kept, in topic order (an exact repeat of a front is dropped)."""
    sources = _sources(db, course, "flashcard", topics)
    if not sources:
        return None
    cards, seen = [], set()
    for g in sources:
        for c in _cap(json.loads(g.payload_json or "{}").get("cards") or [], per_topic):
            key = (c.get("front") or "").strip().lower()
            if key and key not in seen:
                seen.add(key)
                cards.append(c)
    return _new_item(db, course, teacher_id, sources[0], "flashcard", f"Flashcards: {heading}", {"cards": cards}, sources)


def merge_study_guides(db: Session, course, teacher_id: int, heading: str, topics: List[str], points_per_topic: int = 0) -> Optional[int]:
    """One study guide for the day. Each topic's summary, worked example and connections are kept under the topic's name;
    key points, terms, formulae and common mistakes are joined into single lists (repeats dropped)."""
    sources = _sources(db, course, "study_guide", topics)
    if not sources:
        return None
    pays = [(g, json.loads(g.payload_json or "{}")) for g in sources]

    def joined(field: str) -> Optional[str]:
        parts = [f"{g.concept_name}\n{p[field].strip()}" for g, p in pays if (p.get(field) or "").strip()]
        return "\n\n".join(parts) or None

    def merged_list(field: str, key=lambda x: str(x).strip().lower(), cap: int = 0) -> List[Any]:
        out, seen = [], set()
        for _, p in pays:
            for x in _cap(p.get(field) or [], cap):
                if key(x) not in seen:
                    seen.add(key(x))
                    out.append(x)
        return out

    payload = {
        "summary": joined("summary") or "",
        "key_points": merged_list("key_points", cap=points_per_topic),
        "key_terms": merged_list("key_terms", key=lambda t: str(t.get("term", "")).strip().lower()),
        "formulae": merged_list("formulae"),
        "worked_example": joined("worked_example"),
        "common_mistakes": merged_list("common_mistakes"),
        "connections": joined("connections"),
    }
    return _new_item(db, course, teacher_id, sources[0], "study_guide", f"Study Guide: {heading}", payload, sources)


def auto_merge_days(db: Session, course, per_week: int) -> Dict[str, int]:
    """The auto rule: once every topic of a day has its slides (or notes), merge them into one item - once per day."""
    made = {"slides": 0, "notes": 0, "flashcards": 0, "guides": 0}
    for d in schedule_days(db, course.id, per_week):
        topics, heading = d["topics"], d["heading"]
        deck_topics = {g.concept_name.strip().lower() for g in db.query(GeneratedContent).filter(
            GeneratedContent.course_id == course.id, GeneratedContent.content_type == "slides").all()
            if not json.loads(g.payload_json or "{}").get("merged_from")}
        already = db.query(GeneratedContent.id).filter(
            GeneratedContent.course_id == course.id, GeneratedContent.content_type == "slides",
            GeneratedContent.title.like(f"Slides: {heading}%")).first()
        if not already and all(t.lower() in deck_topics for t in topics) and merge_slides(db, course, course.teacher_id, heading, topics):
            made["slides"] += 1
        note_topics = {n.topic_name.strip().lower() for n in db.query(LectureNote).filter(LectureNote.course_id == course.id).all()}
        has_note = db.query(LectureNote.id).filter(LectureNote.course_id == course.id, LectureNote.topic_name == heading).first()
        if not has_note and all(t.lower() in note_topics for t in topics) and merge_notes(db, course, course.teacher_id, heading, d["week_label"], topics):
            made["notes"] += 1
        for ctype, label, fn, key in (("flashcard", "Flashcards", merge_flashcards, "flashcards"), ("study_guide", "Study Guide", merge_study_guides, "guides")):
            have = {g.concept_name.strip().lower() for g in db.query(GeneratedContent).filter(
                GeneratedContent.course_id == course.id, GeneratedContent.content_type == ctype).all()
                if not json.loads(g.payload_json or "{}").get("merged_from")}
            done = db.query(GeneratedContent.id).filter(
                GeneratedContent.course_id == course.id, GeneratedContent.content_type == ctype,
                GeneratedContent.title == f"{label}: {heading}").first()
            if not done and all(t.lower() in have for t in topics) and fn(db, course, course.teacher_id, heading, topics):
                made[key] += 1
    return made
