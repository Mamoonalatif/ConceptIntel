"""Helpers shared by the content-generation route modules (no endpoints here).

  _get_owned_content    - load a generated item, 404 if missing / 403 if another teacher's
  _to_out               - GeneratedContent row -> GeneratedContentOut
  _lookup_concept_node  - fetch a concept node from the course graph (404 if absent)
  _resolve_target_concept - resolve the concept (and optional parent) a request is about
"""
import json

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core import depth as depth_rules
from app.database.models import GeneratedContent, CLO, Assignment
from app.content_generation.schemas import GenerateContentRequest, GeneratedContentOut
from app.knowledge_graph.services import neo4j_service


def _get_owned_content(db: Session, course_id: int, content_id: int, teacher_id: int) -> GeneratedContent:
    """Loads a generated item in this course, raising 404 if missing and 403 if another teacher created it."""
    item = db.query(GeneratedContent).filter(
        GeneratedContent.id == content_id, GeneratedContent.course_id == course_id
    ).first()
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content item not found")
    if item.created_by_teacher_id != teacher_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only manage content you generated.")
    return item


def _to_out_many(items: list, db: Session) -> list:
    """Converts a list of rows with two queries in total (CLO codes, linked assignments) instead of two per item -
    against the remote database every query costs a network round trip."""
    clo_ids = {i.clo_id for i in items if i.clo_id}
    clo_codes = {c.id: c.code for c in db.query(CLO.id, CLO.code).filter(CLO.id.in_(clo_ids)).all()} if clo_ids else {}
    assignment_ids = {i.id for i in items if i.content_type == "assignment"}
    linked = {}
    if assignment_ids:
        for a in db.query(Assignment.id, Assignment.source_content_id).filter(Assignment.source_content_id.in_(assignment_ids)).all():
            linked.setdefault(a.source_content_id, a.id)
    return [_to_out(i, db, clo_codes, linked) for i in items]


def _to_out(item: GeneratedContent, db: Session, clo_codes: dict | None = None, linked: dict | None = None) -> GeneratedContentOut:
    """Converts a GeneratedContent row to its API model (parses payload JSON, adds CLO code and linked assignment id).
    clo_codes / linked are optional pre-loaded lookups (see _to_out_many)."""
    clo_code = None
    if item.clo_id:
        if clo_codes is not None:
            clo_code = clo_codes.get(item.clo_id)
        else:
            clo = db.query(CLO).filter(CLO.id == item.clo_id).first()
            clo_code = clo.code if clo else None
    assignment_id = None
    if item.content_type == "assignment":
        if linked is not None:
            assignment_id = linked.get(item.id)
        else:
            assignment = db.query(Assignment).filter(Assignment.source_content_id == item.id).first()
            assignment_id = assignment.id if assignment else None
    return GeneratedContentOut(
        id=item.id, course_id=item.course_id, concept_node_id=item.concept_node_id,
        concept_name=item.concept_name, content_type=item.content_type, title=item.title,
        payload=json.loads(item.payload_json), status=item.status,
        difficulty=item.difficulty or "Medium",
        grounded_excerpts=item.grounded_excerpts or 0,
        language=item.language or "English",
        clo_id=item.clo_id, clo_code=clo_code, assignment_id=assignment_id,
        created_by_teacher_id=item.created_by_teacher_id, reviewed_by_id=item.reviewed_by_id,
        reviewed_at=item.reviewed_at, review_notes=item.review_notes, created_at=item.created_at,
    )


def _lookup_concept_node(catalog_id: int, concept_node_id: str) -> dict:
    """Looks the concept up from the graph rather than trusting client-supplied text -
    the frontend only needs to send the id."""
    graph = neo4j_service.get_catalog_graph(catalog_id)
    node = next((n for n in graph.get("nodes", []) if n.get("id") == concept_node_id), None)
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Concept not found in this course's concept graph.")
    return node


def depth_note(depth) -> str:
    """How deeply the course teaches the concept, as a line the generator follows (empty for Core). Added to the
    description only AFTER course material is retrieved, so it never changes what gets retrieved."""
    text = depth_rules.instruction(depth)
    return f"\n\n{text}" if text else ""


def _resolve_target_concept(catalog_id: int, payload: GenerateContentRequest) -> dict:
    """Resolve which concept(s) the material is actually about.

    Returns {node_id, name, description, parent_name, parent_description, combine}.

    The client only ever sends the concept the teacher is looking at; the parent is
    resolved here from Neo4j, so a parent node id never has to exist on the frontend.
    Edge direction is prerequisite -> dependent, so a parent is the SOURCE of an edge
    pointing at this concept.
    """
    node = _lookup_concept_node(catalog_id, payload.concept_node_id)
    parents = neo4j_service.get_concept_parents(catalog_id, payload.concept_node_id)
    parent = parents[0] if parents else None
    concept_name = node.get("name") or payload.concept_name
    concept_desc = node.get("description") or ""

    if payload.target in ("parent", "combined") and not parent:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"'{concept_name}' has no prerequisite concept in this course's concept "
                "graph, so there is nothing to combine it with or generate in its place."
            ),
        )

    if payload.target == "parent":
        # The parent replaces the concept entirely; nothing is passed as orientation.
        return {
            "node_id": parent["id"], "name": parent["name"],
            "description": parent.get("description") or "", "depth": parent.get("depth"),
            "parent_name": "", "parent_description": "", "combine": False,
        }

    return {
        # Combined material is still filed against the concept the teacher chose, not
        # the parent: that is where they will look for it, and it is the concept whose
        # mastery the material is meant to move.
        "node_id": payload.concept_node_id,
        "name": concept_name,
        "description": concept_desc, "depth": node.get("depth"),
        "parent_name": parent["name"] if parent else "",
        "parent_description": (parent.get("description") or "") if parent else "",
        "combine": payload.target == "combined",
    }


def ensure_groundable(db, course_id: int, payload, target: dict) -> None:
    """Refuses a generation request that has nothing from the course to be based on, BEFORE the teacher's
    daily quota is spent - a refusal never reaches the model, so it must not cost a generation.
    A supplied document is its own grounding; otherwise the course material must have something relevant."""
    from app.rag.retrieval import retrieve_or_raise, GroundingError, USE_MATERIAL_REQUIRED_MESSAGE
    if (payload.source_text or "").strip():
        return
    if not payload.use_course_material:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=USE_MATERIAL_REQUIRED_MESSAGE)
    try:
        retrieve_or_raise(db, course_id, target["name"], target["description"])
    except GroundingError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
