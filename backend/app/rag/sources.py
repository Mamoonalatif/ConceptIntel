# Maps weak concepts back to the uploaded lecture material that covers them, so feedback can say
# "Review in lecture: PF_CH01.pdf, Chapter 2". Two signals, both already stored:
#   1. the concept graph's ChapterContext links (concept -> chapter) joined to FileChapterSegment
#      (chapter -> file), when the course went through outline-first generation;
#   2. a text match of the concept name against the file's RAG chunks (ContentChunk), which also
#      gives the page and a short excerpt. This works even for courses without chapters.
# Everything here is best-effort: a Neo4j outage or an empty course just yields no sources.
import logging
import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session, defer

from app.database.models import (
    ContentChunk, Course, FileChapterSegment, OutlineChapter, UploadedFile,
)

logger = logging.getLogger("conceptintel")

MAX_SOURCES_PER_CONCEPT = 3
EXCERPT_CHARS = 220


def make_excerpt(text: str, needle: str, width: int = EXCERPT_CHARS) -> str:
    """A short single-line window of `text` around the first occurrence of `needle`."""
    flat = re.sub(r"\s+", " ", text or "").strip()
    if not flat:
        return ""
    idx = flat.lower().find((needle or "").lower()) if needle else -1
    start = max(0, idx - width // 3) if idx >= 0 else 0
    piece = flat[start:start + width].strip()
    return ("..." if start > 0 else "") + piece + ("..." if start + width < len(flat) else "")


def make_label(filename: str, chapter_number: Optional[int], page_number: Optional[int]) -> str:
    """'PF_CH01.pdf, Chapter 2, p. 14' - the text shown next to 'Review in lecture:'."""
    parts = [filename]
    if chapter_number is not None:
        parts.append(f"Chapter {chapter_number}")
    if page_number is not None:
        parts.append(f"p. {page_number}")
    return ", ".join(parts)


def _rank(entry: dict) -> Tuple[int, int, str]:
    # chunk text match + chapter link beats either alone; stable on filename.
    return (-(int(entry["_chunk"]) + int(entry["_chapter"])), 0, entry["filename"])


def merge_sources(chunk_hits: Sequence[dict], chapter_hits: Sequence[dict], limit: int = MAX_SOURCES_PER_CONCEPT) -> List[dict]:
    """One entry per file. Chunk hits carry page/excerpt, chapter hits carry chapter
    number/title; when both exist for a file they are combined into one entry."""
    by_file: Dict[int, dict] = {}
    for h in chunk_hits:
        e = by_file.setdefault(h["file_id"], {"file_id": h["file_id"], "filename": h["filename"],
                                              "chapter_number": None, "chapter_title": None,
                                              "page_number": None, "excerpt": "", "_chunk": False, "_chapter": False})
        if not e["_chunk"]:
            e.update(page_number=h.get("page_number"), excerpt=h.get("excerpt", ""), _chunk=True)
    for h in chapter_hits:
        e = by_file.setdefault(h["file_id"], {"file_id": h["file_id"], "filename": h["filename"],
                                              "chapter_number": None, "chapter_title": None,
                                              "page_number": None, "excerpt": "", "_chunk": False, "_chapter": False})
        if not e["_chapter"]:
            e.update(chapter_number=h["chapter_number"], chapter_title=h.get("chapter_title"), _chapter=True)
            if not e["excerpt"]:
                e["excerpt"] = h.get("excerpt", "")
    out = []
    for e in sorted(by_file.values(), key=_rank)[:limit]:
        e["label"] = make_label(e["filename"], e["chapter_number"], e["page_number"])
        e["url"] = f"/files/{e['file_id']}"   # same authenticated download route as the Files tab
        e.pop("_chunk"), e.pop("_chapter")
        out.append(e)
    return out


_STOPWORDS = {"and", "the", "of", "in", "to", "for", "with", "using", "basic", "basics", "introduction"}


def name_tokens(name: str) -> List[str]:
    """Distinctive words of a concept name (>= 4 letters, minus filler)."""
    return [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if len(w) >= 4 and w not in _STOPWORDS]


def _best_needle(text: str, name: str) -> str:
    """The full name if it occurs in `text`, else the first of its words that does."""
    low = (text or "").lower()
    if name.lower() in low:
        return name
    return next((t for t in name_tokens(name) if t in low), name)


def _match_chunks(db: Session, course_id: int, file_ids: List[int], name: str) -> List[ContentChunk]:
    """Chunks that mention the concept: the exact name first, otherwise chunks containing at
    least half of the name's distinctive words ('High-Level Programming Languages' still finds a
    slide about 'high-level languages'). Heading matches rank first, then earlier chunks."""
    cond = ContentChunk.text.ilike(f"%{name}%") | ContentChunk.section_heading.ilike(f"%{name}%")
    base = db.query(ContentChunk).filter(ContentChunk.course_id == course_id, ContentChunk.file_id.in_(file_ids))
    rows = base.filter(cond).limit(40).all()
    if not rows:
        tokens = name_tokens(name)
        if tokens:
            any_tok = None
            for t in tokens:
                c = ContentChunk.text.ilike(f"%{t}%") | ContentChunk.section_heading.ilike(f"%{t}%")
                any_tok = c if any_tok is None else (any_tok | c)
            need = (len(tokens) + 1) // 2
            rows = [
                c for c in base.filter(any_tok).limit(120).all()
                if sum(t in f"{c.text} {c.section_heading or ''}".lower() for t in tokens) >= need
            ][:40]
    rows.sort(key=lambda c: (not (c.section_heading and name.lower() in c.section_heading.lower()), c.chunk_index))
    return rows


def find_concept_sources(
    db: Session, course: Course, concepts: Iterable[Tuple[str, str]],
) -> Dict[str, List[dict]]:
    """concepts = [(concept_node_id, concept_name)]. Returns {concept_node_id: [source, ...]}
    (concepts with nothing found map to [])."""
    concepts = [(nid, name) for nid, name in concepts if name]
    result: Dict[str, List[dict]] = {nid: [] for nid, _ in concepts}
    if not concepts:
        return result

    files = {f.id: f for f in db.query(UploadedFile).options(defer(UploadedFile.extracted_text)).filter(
        UploadedFile.course_id == course.id, UploadedFile.material_kind == "material",
        UploadedFile.visible_to_students.is_(True)).all()}   # only names/ids are used; never load a book's full text
    if not files:
        return result

    # chapter number -> [(file_id, chapter_title)] for this course's outline
    chapter_files: Dict[int, List[Tuple[int, str]]] = {}
    if course.catalog_id:
        chapters = {c.id: c for c in db.query(OutlineChapter).filter(OutlineChapter.catalog_id == course.catalog_id).all()}
        if chapters:
            for seg in db.query(FileChapterSegment).filter(
                FileChapterSegment.file_id.in_(list(files)), FileChapterSegment.chapter_id.in_(list(chapters))
            ).all():
                ch = chapters[seg.chapter_id]
                if (seg.file_id, ch.title) not in chapter_files.setdefault(ch.number, []):
                    chapter_files[ch.number].append((seg.file_id, ch.title))

    # concept name -> {chapter number: summary} from the graph (empty if Neo4j is down)
    contexts: Dict[str, Dict[int, str]] = {}
    if course.catalog_id and chapter_files:
        try:
            from app.knowledge_graph.services import neo4j_service
            for row in neo4j_service.get_chapter_contexts(course.catalog_id, [n for _, n in concepts]):
                contexts.setdefault(row["concept_name"], {})[row["chapter_number"]] = row.get("summary") or ""
        except Exception as e:
            logger.warning(f"Chapter lookup for concept sources failed: {e}")

    for node_id, name in concepts:
        chunk_hits: List[dict] = []
        try:
            rows = _match_chunks(db, course.id, list(files), name)
            for c in rows:
                chunk_hits.append({
                    "file_id": c.file_id, "filename": files[c.file_id].filename,
                    "page_number": c.page_number, "excerpt": make_excerpt(c.text, _best_needle(c.text, name)),
                })
        except Exception as e:
            logger.warning(f"Chunk lookup for '{name}' failed: {e}")
            db.rollback()
        chapter_hits = []
        for ch_no, summary in sorted(contexts.get(name, {}).items()):
            for file_id, title in chapter_files.get(ch_no, []):
                chapter_hits.append({"file_id": file_id, "filename": files[file_id].filename,
                                     "chapter_number": ch_no, "chapter_title": title,
                                     "excerpt": make_excerpt(summary, "")})
        merged = merge_sources(chunk_hits, chapter_hits)
        # A chunk-only hit still deserves a chapter label if its file maps to exactly one chapter.
        for entry in merged:
            if entry["chapter_number"] is None:
                owners = [(n, t) for n, lst in chapter_files.items() for fid, t in lst if fid == entry["file_id"]]
                if len(owners) == 1:
                    entry["chapter_number"], entry["chapter_title"] = owners[0]
                    entry["label"] = make_label(entry["filename"], entry["chapter_number"], entry["page_number"])
        result[node_id] = merged
    return result
