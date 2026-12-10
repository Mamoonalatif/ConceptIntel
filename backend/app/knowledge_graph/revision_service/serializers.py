"""Serializers for the revision workflow: DB rows (with JSON text columns) -> plain dicts
matching the EditProposalResponse / GraphRevisionResponse schemas."""
import json
from typing import Any, Dict

from app.database.models import GraphRevision, GraphEditProposal


# Serializers: convert DB rows (with JSON text columns) into plain dicts matching the response schemas.
def serialize_edit_proposal(proposal: GraphEditProposal) -> Dict[str, Any]:
    """Builds an EditProposalResponse-shaped dict from a GraphEditProposal row."""
    return {
        "id": proposal.id,
        "catalog_id": proposal.catalog_id,
        "course_id": proposal.course_id,
        "teacher_id": proposal.teacher_id,
        "operation": proposal.operation,
        "payload": json.loads(proposal.payload_json),
        "status": proposal.status,
        "coordinator_id": proposal.coordinator_id,
        "coordinator_decision_at": proposal.coordinator_decision_at,
        "coordinator_notes": proposal.coordinator_notes,
        "created_at": proposal.created_at,
    }


def serialize_revision(revision: GraphRevision) -> Dict[str, Any]:
    """Builds a GraphRevisionResponse-shaped dict from a GraphRevision row."""
    return {
        "id": revision.id,
        "job_id": revision.job_id,
        "catalog_id": revision.catalog_id,
        "is_initial": revision.is_initial,
        "diff": json.loads(revision.diff_json),
        "submitted_by_teacher_id": revision.submitted_by_teacher_id,
        "status": revision.status,
        "teacher_reviewed_by_id": revision.teacher_reviewed_by_id,
        "teacher_reviewed_at": revision.teacher_reviewed_at,
        "teacher_edit_notes": revision.teacher_edit_notes,
        "coordinator_id": revision.coordinator_id,
        "coordinator_decision_at": revision.coordinator_decision_at,
        "coordinator_notes": revision.coordinator_notes,
        "created_at": revision.created_at,
    }
