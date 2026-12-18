# Pydantic request/response models for the content-processing (graph build and review) API.
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime


# Body for starting a pipeline run.
class TriggerPipelineRequest(BaseModel):
    # Optional free-text hint from the teacher (e.g. "these are CLOs for chapters 3-5,
    # treat as authoritative outcomes") - folded into the AI cleaning/structuring prompt.
    teacher_notes: Optional[str] = None


# API view of a pipeline job and its current status.
class GraphBuildJobResponse(BaseModel):
    id: int
    catalog_id: int
    course_id: int
    triggered_by_teacher_id: int
    status: str
    teacher_notes: Optional[str] = None
    error_message: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# One concept in a proposed diff, flagged new or matched to an existing catalog concept.
class ConceptDiffItem(BaseModel):
    name: str
    description: str
    difficulty: str
    importance_score: int = 5
    learning_outcomes: str = ""
    prerequisites: List[str] = []
    is_new: bool = True  # False if it matched an existing concept already in the catalog graph
    # How much of this concept the course teaches: "Intro" (awareness only), "Core" (the normal level) or
    # "Detailed" (in depth). Set from the course outline's wording for the topic; the teacher can change it.
    depth: str = ""


# ── Hierarchy (Chapter -> Topic -> Concept) pieces of a diff. All optional/defaulted so
# diffs saved before the hierarchy existed still validate. ──────────────────────────
class OutlineTopicItem(BaseModel):
    name: str
    # True for a topic the AI found in the book that the approved outline does not list - flagged for the
    # teacher to accept, rename or merge into an outline topic before it reaches the graph.
    extra: bool = False


class OutlineChapterItem(BaseModel):
    number: int
    title: str
    topics: List[OutlineTopicItem] = []


class TopicConceptLink(BaseModel):
    """Topic COVERS concept - for a concept that is new OR already in the graph."""
    chapter_number: int
    topic_name: str
    concept_name: str


class ChapterContextItem(BaseModel):
    """What one chapter says about one concept. `adds_nothing` marks a chapter that
    merely re-uses an existing concept: the link is kept, the summary stays empty."""
    concept_name: str
    chapter_number: int
    summary: str = ""
    learning_outcomes: str = ""
    adds_nothing: bool = False
    linked_existing: bool = False  # concept already existed (graph or earlier chapter)
    # Verbatim passage of the uploaded book text this context was drawn from (found by text search, never
    # written by the model), so a reviewer can check the concept against its source. "" = no clear passage.
    evidence: str = ""
    evidence_section: str = ""


# Allowed typed relations between concepts (besides PREREQUISITE, which has its own field on a concept).
# PART_OF / EXAMPLE_OF / APPLIED_IN are directed (source -> target; "source is used when doing target");
# CONTRASTS_WITH / RELATED_TO are symmetric.
RELATION_TYPES = ("PART_OF", "EXAMPLE_OF", "CONTRASTS_WITH", "RELATED_TO", "APPLIED_IN")


class ConceptRelationItem(BaseModel):
    source: str
    target: str
    type: str


class PrerequisiteNote(BaseModel):
    """Why one prerequisite link exists, so a teacher can check it: a short reason, how sure the reviewer was
    (0-1) and the book section the dependent concept comes from. Empty fields mean "no support found" - never
    invented. `review` marks a link worth a second look (low confidence or no answer)."""
    concept: str
    prerequisite: str
    reason: str = ""
    confidence: Optional[float] = None
    source: str = ""
    review: bool = False


# The proposed set of concept changes plus summary counts.
class GraphDiff(BaseModel):
    concepts: List[ConceptDiffItem] = []
    new_concept_count: int = 0
    matched_existing_count: int = 0
    new_relationship_count: int = 0
    # Present only for hierarchical (chapter-aware) runs.
    chapters: List[OutlineChapterItem] = []
    topic_links: List[TopicConceptLink] = []
    chapter_contexts: List[ChapterContextItem] = []
    relations: List[ConceptRelationItem] = []
    prerequisite_notes: List[PrerequisiteNote] = []


# API view of a proposed graph revision and its teacher/coordinator review state.
class GraphRevisionResponse(BaseModel):
    id: int
    job_id: int
    catalog_id: int
    is_initial: bool
    diff: GraphDiff
    submitted_by_teacher_id: int
    status: str
    teacher_reviewed_by_id: Optional[int] = None
    teacher_reviewed_at: Optional[datetime] = None
    teacher_edit_notes: Optional[str] = None
    coordinator_id: Optional[int] = None
    coordinator_decision_at: Optional[datetime] = None
    coordinator_notes: Optional[str] = None
    created_at: datetime


# Teacher decision on a revision (optionally with an edited diff).
class TeacherReviewRequest(BaseModel):
    action: str  # "confirm" or "reject"
    edited_diff: Optional[GraphDiff] = None  # if provided, replaces the proposed diff before it moves on
    notes: Optional[str] = None


# Coordinator approve/reject decision on a revision.
class CoordinatorDecisionRequest(BaseModel):
    action: str  # "approve" or "reject"
    notes: Optional[str] = None
