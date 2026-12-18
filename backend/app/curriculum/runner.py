"""Runs one chapter-aware graph-build job end to end (extract -> link -> diff -> revision).

Same job table, statuses and review path as the flat pipeline
(content_processing/pipeline_service.py): the job ends in AwaitingTeacherReview with a
GraphRevision whose diff then goes through teacher review and coordinator approval.
"""
import logging
from typing import Any, Dict, List

from app.content_processing.pipeline_service import _fail_job, _get_job_or_raise, _update_status
from app.curriculum import service
from app.curriculum.hierarchy import (
    _default_annotate, _default_check_prereqs, _default_group, _default_refine, build_hierarchy_diff, extract_chapter_concepts,
)
from app.curriculum.llm import begin_run_guard, end_run_guard
from app.database.connection import SessionLocal
from app.database.models import CourseCatalog, GraphBuildJobChapter
from app.knowledge_graph import revision_service
from app.knowledge_graph.services import neo4j_service

logger = logging.getLogger("conceptintel.curriculum.runner")


def run_hierarchy_job(job_id: int) -> int:
    """Returns the new GraphRevision id. Any failure marks the job Failed with the reason."""
    db = SessionLocal()
    guard, guard_token = begin_run_guard()
    try:
        job = _get_job_or_raise(db, job_id)
        _update_status(db, job, "ExtractingText")

        selected_ids = [r.chapter_id for r in db.query(GraphBuildJobChapter).filter(GraphBuildJobChapter.job_id == job_id)]
        outline = service.get_outline(db, job.catalog_id)
        outline_dicts: List[Dict[str, Any]] = [
            {"id": c.id, "number": c.number, "title": c.title, "topics": [t.name for t in c.topics]} for c in outline
        ]
        texts = service.chapter_texts(db, job.course_id, selected_ids)
        selected = [c for c in outline_dicts if c["id"] in selected_ids]
        empty = [c["number"] for c in selected if not texts.get(c["id"], "").strip()]
        if empty:
            raise ValueError(f"No text could be located for chapter(s) {empty}; nothing to generate from.")

        _update_status(db, job, "CleaningAndStructuring")
        catalog = db.query(CourseCatalog).filter(CourseCatalog.id == job.catalog_id).first()
        course_name = catalog.name if catalog else f"Course #{job.catalog_id}"

        # strict: an unreachable graph must fail the job, not silently produce a diff
        # that treats every concept as new.
        try:
            existing_nodes = neo4j_service.get_catalog_graph(job.catalog_id, strict=True)["nodes"]
        except ConnectionError:
            raise ValueError("The concept graph database (Neo4j) could not be reached, so the run was "
                             "stopped before using any AI calls. Try again in a minute.")
        existing_contexts = neo4j_service.get_chapter_contexts(job.catalog_id)

        known_names = [n.get("name", "") for n in existing_nodes]
        candidates: Dict[int, List[Dict[str, Any]]] = {}
        for chapter in selected:
            found = extract_chapter_concepts(chapter, texts[chapter["id"]], course_name, known_names)
            candidates[chapter["number"]] = found
            known_names += [c["name"] for c in found if c["name"] not in known_names]

        _update_status(db, job, "Diffing")
        diff = build_hierarchy_diff(outline_dicts, candidates, existing_nodes, existing_contexts,
                                    check_prereqs=lambda items: _default_check_prereqs(items, course_name),
                                    refine=lambda names, batch: _default_refine(names, batch, course_name),
                                    group=lambda items: _default_group(items, course_name),
                                    annotate=lambda items: _default_annotate(items, course_name))
        revision = revision_service.create_revision(db, job, job.catalog_id, diff)
        _update_status(db, job, "AwaitingTeacherReview")
        logger.info("Hierarchy job %d finished: %s", job_id, guard.summary())
        return revision.id
    except Exception as e:
        logger.error("Hierarchy job %d failed after %s: %s", job_id, guard.summary(), e)
        _fail_job(job_id, str(e))
        raise
    finally:
        end_run_guard(guard_token)
        db.close()
