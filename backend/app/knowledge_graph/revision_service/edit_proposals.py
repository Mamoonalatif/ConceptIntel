"""Manual graph edit workflow: a teacher's single node/relationship edit is recorded as a Pending
GraphEditProposal (propose_edit); only a coordinator's approval (decide_edit_proposal ->
_apply_edit_operation) writes it into Neo4j."""
import json
from datetime import datetime
from typing import Any, Dict

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.database.models import GraphEditProposal
from app.knowledge_graph.services import neo4j_service
from app.notifications.service import create_notification
from app.notifications.types import NotificationType


def propose_edit(
    db: Session, catalog_id: int, course_id: int, teacher_id: int,
    operation: str, payload: Dict[str, Any]
) -> GraphEditProposal:
    """
    Records one manual graph edit (add/update/delete a node, add/delete a
    relationship) made by a teacher in the Concept Graph UI as Pending -
    nothing is written to Neo4j here. See decide_edit_proposal for the only
    place a manual edit actually reaches the graph database.
    """
    proposal = GraphEditProposal(
        catalog_id=catalog_id,
        course_id=course_id,
        teacher_id=teacher_id,
        operation=operation,
        payload_json=json.dumps(payload),
        status="Pending",
    )
    db.add(proposal)
    db.commit()
    db.refresh(proposal)
    return proposal


def _apply_edit_operation(catalog_id: int, operation: str, payload: Dict[str, Any]) -> None:
    """Writes one approved manual edit into Neo4j. Mirrors the same node/relationship
    logic knowledge_graph/routes.py used to run immediately, before edits required
    coordinator approval."""
    if operation == "create_node":
        neo4j_service.create_concept_node(
            catalog_id=catalog_id,
            name=payload["name"],
            description=payload.get("description", ""),
            difficulty=payload.get("difficulty", "Medium"),
            importance_score=payload.get("importance_score", 5),
            learning_outcomes=payload.get("learning_outcomes", ""),
        )
    elif operation == "update_node":
        neo4j_service.update_concept_node(
            catalog_id=catalog_id,
            node_id=payload["node_id"],
            name=payload["name"],
            description=payload["description"],
            difficulty=payload["difficulty"],
            material=payload.get("material"),
        )
    elif operation == "delete_node":
        neo4j_service.delete_concept_node(catalog_id, payload["node_id"])
    elif operation == "create_relationship":
        existing_names = neo4j_service.get_existing_concept_names(catalog_id)
        lower_names = [n.lower().strip() for n in existing_names]
        if payload["source_name"].lower().strip() not in lower_names:
            neo4j_service.create_concept_node(
                catalog_id, payload["source_name"], f"Concept: {payload['source_name']}", "Medium"
            )
        if payload["target_name"].lower().strip() not in lower_names:
            neo4j_service.create_concept_node(
                catalog_id, payload["target_name"], f"Concept: {payload['target_name']}", "Medium"
            )
        neo4j_service.create_prerequisite_relationship(catalog_id, payload["source_name"], payload["target_name"])
    elif operation == "delete_relationship":
        neo4j_service.delete_relationship(catalog_id, payload["source_id"], payload["target_id"])
    elif operation == "update_material":
        neo4j_service.update_concept_material(catalog_id, payload["node_id"], payload["material"])
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown edit operation: {operation}")


def decide_edit_proposal(db: Session, proposal_id: int, approve: bool, coordinator_id: int, notes: str = None) -> GraphEditProposal:
    """
    Course Coordinator approves or rejects one pending manual edit. On approval,
    the edit is applied to Neo4j right here - this is the only place a manual
    edit ever reaches the graph database.
    """
    proposal = db.query(GraphEditProposal).filter(GraphEditProposal.id == proposal_id).first()
    if not proposal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Edit proposal not found")
    if proposal.status != "Pending":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Edit proposal is not pending (current status: {proposal.status})."
        )

    payload = json.loads(proposal.payload_json)
    if approve:
        _apply_edit_operation(proposal.catalog_id, proposal.operation, payload)
        proposal.status = "Approved"
    else:
        proposal.status = "Rejected"

    proposal.coordinator_id = coordinator_id
    proposal.coordinator_decision_at = datetime.utcnow()
    proposal.coordinator_notes = notes

    db.commit()
    db.refresh(proposal)

    # Same reasoning as coordinator_decide: without this the proposing teacher never
    # learns their edit was rejected. Best-effort - an already-applied edit must not
    # be undone by a notification failure.
    try:
        if proposal.teacher_id:
            note_suffix = f" Coordinator's note: {notes}" if notes else ""
            operation_label = proposal.operation.replace("_", " ")
            if approve:
                create_notification(
                    db, proposal.teacher_id, NotificationType.GRAPH_EDIT_APPROVED,
                    title="Graph edit approved",
                    message=f"Your '{operation_label}' edit was approved and applied to the shared concept graph.{note_suffix}",
                    link="/teacher",
                )
            else:
                create_notification(
                    db, proposal.teacher_id, NotificationType.GRAPH_EDIT_REJECTED,
                    title="Graph edit rejected",
                    message=f"Your '{operation_label}' edit was not approved by the course coordinator.{note_suffix}",
                    link="/teacher",
                )
    except Exception as e:
        print(f"Warning: failed to notify teacher of edit proposal {proposal.id} decision: {e}")

    return proposal
