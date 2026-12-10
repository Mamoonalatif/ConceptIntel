"""Manual concept-graph edit proposals (mounted under /graph). Every endpoint only records a
GraphEditProposal (HTTP 202); nothing reaches Neo4j until a coordinator approves it.
  POST   /graph/node/{course_id}                                  - propose a new Concept node
  PUT    /graph/node/{course_id}/{node_id}                        - propose updating a node's fields
  DELETE /graph/node/{course_id}/{node_id}                        - propose deleting a node
  POST   /graph/relationship                                      - propose a new prerequisite relationship
  DELETE /graph/relationship/{course_id}/{source_id}/{target_id}  - propose deleting a prerequisite relationship
"""
from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import User
from app.knowledge_graph.schemas import (
    ConceptNodeCreate, ConceptNodeUpdate, RelationshipCreate, EditProposalResponse,
)
from app.knowledge_graph.services import neo4j_service
from app.auth.routes import get_current_teacher
from app.knowledge_graph import revision_service
from app.knowledge_graph.routes._common import _get_owned_course, _resolve_catalog_id, _find_node_or_404

router = APIRouter()


# POST /build/{course_id} used to live here: a legacy path that extracted concepts
# and wrote them STRAIGHT into the shared catalog graph with no review, bypassing
# coordinator approval entirely. Removed deliberately - the shared graph is shared
# across every teacher of a subject, so an unreviewed direct write let one teacher
# change what every other teacher (and AI content generation) sees. All graph
# changes now go through POST /api/content-processing/trigger/{course_id}
# (pipeline -> teacher review -> coordinator approval -> merge) or, for single
# edits, the graph edit-proposal flow below.


# UI→API: KnowledgeGraph.tsx · "Concept Name" button (handleCreateNode) → graphService.createNode
@router.post("/node/{course_id}", status_code=status.HTTP_202_ACCEPTED, response_model=EditProposalResponse)
def create_node(
    course_id: int,
    node_in: ConceptNodeCreate,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Propose a new standalone Concept node. Nothing is written to Neo4j until a
    course coordinator approves this proposal (see /edit-proposals/{id}/approve)."""
    course = _get_owned_course(db, course_id, current_teacher)
    catalog_id = _resolve_catalog_id(course)

    proposal = revision_service.propose_edit(
        db, catalog_id, course_id, current_teacher.id, "create_node",
        {
            "name": node_in.name.strip(),
            "description": node_in.description.strip(),
            "difficulty": node_in.difficulty,
            "importance_score": node_in.importance_score or 5,
            "learning_outcomes": node_in.learning_outcomes or "",
        },
    )
    return revision_service.serialize_edit_proposal(proposal)


# UI→API: KnowledgeGraph.tsx · "Concept Name" button (handleUpdateNode) → graphService.updateNode
@router.put("/node/{course_id}/{node_id}", status_code=status.HTTP_202_ACCEPTED, response_model=EditProposalResponse)
def update_node_properties(
    course_id: int,
    node_id: str,
    node_in: ConceptNodeUpdate,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Propose an update to an existing Concept node's fields. Nothing is written to
    Neo4j until a course coordinator approves this proposal."""
    course = _get_owned_course(db, course_id, current_teacher)
    catalog_id = _resolve_catalog_id(course)

    target_node = _find_node_or_404(catalog_id, node_id)

    name = node_in.name if node_in.name is not None else target_node.get("name")
    description = node_in.description if node_in.description is not None else target_node.get("description")
    difficulty = node_in.difficulty if node_in.difficulty is not None else target_node.get("difficulty")

    payload = {
        "node_id": node_id,
        "name": name, "description": description, "difficulty": difficulty,
        # Current (pre-edit) values, captured here purely so the coordinator's
        # review queue can show a real before/after diff - not read by
        # _apply_edit_operation, which only needs the new values above.
        "old_name": target_node.get("name"),
        "old_description": target_node.get("description"),
        "old_difficulty": target_node.get("difficulty"),
    }
    if node_in.material is not None:
        payload["material"] = node_in.material

    proposal = revision_service.propose_edit(
        db, catalog_id, course_id, current_teacher.id, "update_node", payload,
    )
    return revision_service.serialize_edit_proposal(proposal)


# UI→API: KnowledgeGraph.tsx · "Node" button (handleDeleteNode) → graphService.deleteNode
@router.delete("/node/{course_id}/{node_id}", status_code=status.HTTP_202_ACCEPTED, response_model=EditProposalResponse)
def delete_node(
    course_id: int,
    node_id: str,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Propose deleting a Concept node and its relationships. Nothing is removed from
    Neo4j until a course coordinator approves this proposal."""
    course = _get_owned_course(db, course_id, current_teacher)
    catalog_id = _resolve_catalog_id(course)

    target_node = _find_node_or_404(catalog_id, node_id)

    proposal = revision_service.propose_edit(
        db, catalog_id, course_id, current_teacher.id, "delete_node",
        {
            "node_id": node_id,
            # Captured purely for display in the coordinator's review queue -
            # _apply_edit_operation only needs node_id to run the deletion.
            "name": target_node.get("name"),
            "description": target_node.get("description"),
            "difficulty": target_node.get("difficulty"),
        },
    )
    return revision_service.serialize_edit_proposal(proposal)


# UI→API: KnowledgeGraph.tsx · "Prerequisite Concept" button (handleCreateEdge) → graphService.createPrerequisite
@router.post("/relationship", status_code=status.HTTP_202_ACCEPTED, response_model=EditProposalResponse)
def create_prerequisite(
    rel: RelationshipCreate,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Propose a new prerequisite relationship. `rel.course_id` identifies the section
    the teacher is working from; nothing is written to Neo4j until a course
    coordinator approves this proposal."""
    course = _get_owned_course(db, rel.course_id, current_teacher)
    catalog_id = _resolve_catalog_id(course)

    proposal = revision_service.propose_edit(
        db, catalog_id, rel.course_id, current_teacher.id, "create_relationship",
        {"source_name": rel.source_name.strip(), "target_name": rel.target_name.strip()},
    )
    return revision_service.serialize_edit_proposal(proposal)


# UI→API: KnowledgeGraph.tsx · "LinkId" button (handleDeleteRelationship) → graphService.deleteRelationship
@router.delete("/relationship/{course_id}/{source_id}/{target_id}", status_code=status.HTTP_202_ACCEPTED, response_model=EditProposalResponse)
def delete_prerequisite(
    course_id: int,
    source_id: str,
    target_id: str,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Propose deleting an existing prerequisite relationship. Nothing is removed from
    Neo4j until a course coordinator approves this proposal."""
    course = _get_owned_course(db, course_id, current_teacher)
    catalog_id = _resolve_catalog_id(course)

    graph = neo4j_service.get_catalog_graph(catalog_id)
    source_node = next((n for n in graph["nodes"] if n["id"] == source_id), None)
    target_node = next((n for n in graph["nodes"] if n["id"] == target_id), None)

    proposal = revision_service.propose_edit(
        db, catalog_id, course_id, current_teacher.id, "delete_relationship",
        {
            "source_id": source_id, "target_id": target_id,
            # Captured purely for display in the coordinator's review queue -
            # _apply_edit_operation only needs the ids above to run the deletion.
            "source_name": source_node.get("name") if source_node else source_id,
            "target_name": target_node.get("name") if target_node else target_id,
        },
    )
    return revision_service.serialize_edit_proposal(proposal)
