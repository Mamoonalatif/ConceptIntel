"""AI-assisted concept material proposals (mounted under /graph). Both endpoints only record a
GraphEditProposal (HTTP 202); a coordinator must approve before Neo4j changes.
  POST /graph/node/{course_id}/{node_id}/material/generate - AI-generate a node's detailed material from course content (RAG)
  POST /graph/node/{course_id}/{node_id}/material/edit     - AI-refine a node's existing material from an instruction
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import User, CLO, ConceptCLOMap
from app.knowledge_graph.schemas import EditProposalResponse, MaterialGenerateRequest, MaterialEditRequest
from app.auth.routes import get_current_teacher
from app.knowledge_graph import revision_service
from app.content_processing.pipeline_service import get_course_outline_text
from app.content_generation.service import generate_concept_material, edit_concept_material
from app.rag.retrieval import retrieve_or_raise, format_excerpts, GroundingError
from app.knowledge_graph.routes._common import _get_owned_course, _resolve_catalog_id, _find_node_or_404

router = APIRouter()


# UI→API: KnowledgeGraph.tsx · "Busy" button (handleGenerateMaterial) → graphService.generateNodeMaterial
@router.post("/node/{course_id}/{node_id}/material/generate", status_code=status.HTTP_202_ACCEPTED, response_model=EditProposalResponse)
def generate_node_material(
    course_id: int,
    node_id: str,
    request: MaterialGenerateRequest,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """AI-generate the full, detailed teaching material for a concept node from the
    course's own uploaded content (via RAG retrieval). Nothing is written to Neo4j
    until a course coordinator approves this proposal - same flow as any other node
    edit (see /edit-proposals/{id}/approve)."""
    course = _get_owned_course(db, course_id, current_teacher)
    catalog_id = _resolve_catalog_id(course)

    target_node = _find_node_or_404(catalog_id, node_id)

    # Teaching material is always written from the course's own uploaded content, never from general knowledge.
    try:
        hits = retrieve_or_raise(
            db, course_id, target_node.get("name", ""), target_node.get("description", ""), top_k=14,
        )
    except GroundingError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    rag_context = format_excerpts(hits, max_chars=10000)

    course_outline = ""
    try:
        course_outline = get_course_outline_text(db, course_id)
    except Exception as e:
        print(f"Warning: could not load course outline for course {course_id}: {str(e)}")

    # CLOs already linked to this concept (via the outcomes module's AI-suggested or
    # teacher-confirmed ConceptCLOMap rows) - so the material actually gets written
    # to address them, not just sit next to them in an unrelated table.
    clos = [
        {"code": c.code, "title": c.title, "description": c.description or ""}
        for c in (
            db.query(CLO)
            .join(ConceptCLOMap, ConceptCLOMap.clo_id == CLO.id)
            .filter(ConceptCLOMap.catalog_id == catalog_id, ConceptCLOMap.concept_node_id == node_id)
            .order_by(CLO.code.asc())
            .all()
        )
    ]

    material = generate_concept_material(
        concept_name=target_node.get("name", ""),
        concept_description=target_node.get("description", ""),
        rag_context=rag_context,
        course_outline=course_outline,
        instruction=request.instruction,
        clos=clos,
    )

    proposal = revision_service.propose_edit(
        db, catalog_id, course_id, current_teacher.id, "update_material",
        {
            "node_id": node_id,
            "material": material,
            "old_material": target_node.get("material") or "",
        },
    )
    return revision_service.serialize_edit_proposal(proposal)


# UI→API: KnowledgeGraph.tsx · "MaterialInstruction" button (handleEditMaterial) → graphService.editNodeMaterial
@router.post("/node/{course_id}/{node_id}/material/edit", status_code=status.HTTP_202_ACCEPTED, response_model=EditProposalResponse)
def edit_node_material(
    course_id: int,
    node_id: str,
    request: MaterialEditRequest,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """AI-refine the existing detailed material for a concept node based on a
    targeted teacher instruction (not a full regeneration). Same coordinator-approval
    flow as generate_node_material above."""
    course = _get_owned_course(db, course_id, current_teacher)
    catalog_id = _resolve_catalog_id(course)

    target_node = _find_node_or_404(catalog_id, node_id)

    current_material = target_node.get("material") or ""
    if not current_material.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This node has no material yet - generate it first before refining it.",
        )

    material = edit_concept_material(current_material, request.instruction)

    proposal = revision_service.propose_edit(
        db, catalog_id, course_id, current_teacher.id, "update_material",
        {
            "node_id": node_id,
            "material": material,
            "old_material": current_material,
        },
    )
    return revision_service.serialize_edit_proposal(proposal)
