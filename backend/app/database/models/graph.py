"""Knowledge-graph build jobs, graph revisions and edit proposals."""
from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, Text, Boolean, UniqueConstraint, func
from sqlalchemy.orm import relationship
from app.database.connection import Base

class GraphBuildJob(Base):
    """Tracks one run of the content-processing pipeline (AI cleaning/structuring →
    diff against the shared catalog graph → teacher/coordinator review), from trigger
    to merge. A course's catalog may accumulate many jobs over time as different
    teachers upload more material."""
    __tablename__ = "graph_build_jobs"

    id = Column(Integer, primary_key=True, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), index=True, nullable=False)
    course_id = Column(Integer, ForeignKey("courses.id"), index=True, nullable=False)  # the section that triggered it
    triggered_by_teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)

    # "Queued", "ExtractingText", "CleaningAndStructuring", "Diffing",
    # "AwaitingTeacherReview", "AwaitingCoordinatorApproval", "Merged", "Rejected", "Failed"
    status = Column(String, default="Queued", nullable=False)

    teacher_notes = Column(Text, nullable=True)  # optional free-text hint fed into the generation prompt
    airflow_run_id = Column(String, nullable=True)
    error_message = Column(Text, nullable=True)

    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

class GraphBuildJobChapter(Base):
    """The chapters a hierarchical graph-build job was asked to generate concepts for."""
    __tablename__ = "graph_build_job_chapters"
    __table_args__ = (UniqueConstraint("job_id", "chapter_id", name="uq_job_chapter"),)

    id = Column(Integer, primary_key=True, index=True)
    job_id = Column(Integer, ForeignKey("graph_build_jobs.id"), nullable=False, index=True)
    chapter_id = Column(Integer, ForeignKey("outline_chapters.id"), nullable=False, index=True)

class GraphRevision(Base):
    """A proposed change-set to a catalog course's shared concept graph, produced by
    one GraphBuildJob. Nothing here is written to Neo4j until status == 'Approved'."""
    __tablename__ = "graph_revisions"

    id = Column(Integer, primary_key=True, index=True)
    job_id = Column(Integer, ForeignKey("graph_build_jobs.id"), index=True, nullable=False)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), index=True, nullable=False)

    is_initial = Column(Boolean, default=False, nullable=False)  # True if the catalog had no graph yet
    diff_json = Column(Text, nullable=False)  # JSON: added/modified concepts + relationships

    submitted_by_teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)

    # "PendingTeacherReview", "PendingCoordinatorApproval", "Approved", "Rejected"
    status = Column(String, default="PendingTeacherReview", nullable=False)

    teacher_reviewed_by_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    teacher_reviewed_at = Column(DateTime, nullable=True)
    teacher_edit_notes = Column(Text, nullable=True)

    coordinator_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    coordinator_decision_at = Column(DateTime, nullable=True)
    coordinator_notes = Column(Text, nullable=True)

    created_at = Column(DateTime, server_default=func.now())

class GraphEditProposal(Base):
    """A single manual graph edit (add/update/delete a node, add/delete a relationship)
    made by a teacher directly in the Concept Graph UI - as opposed to a bulk
    GraphRevision produced by the AI content-processing pipeline. Nothing here is
    written to Neo4j until status == 'Approved': every manual edit, not just the
    initial AI-built graph, needs course coordinator sign-off before it's live."""
    __tablename__ = "graph_edit_proposals"

    id = Column(Integer, primary_key=True, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), index=True, nullable=False)
    course_id = Column(Integer, ForeignKey("courses.id"), index=True, nullable=False)  # the section the teacher edited from
    teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)

    # "create_node", "update_node", "delete_node", "create_relationship",
    # "delete_relationship", "update_material" (AI-generated/refined concept material)
    operation = Column(String, nullable=False)
    payload_json = Column(Text, nullable=False)  # JSON: operation-specific fields (see revision_service.py)

    # "Pending", "Approved", "Rejected"
    status = Column(String, default="Pending", nullable=False)

    coordinator_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    coordinator_decision_at = Column(DateTime, nullable=True)
    coordinator_notes = Column(Text, nullable=True)

    created_at = Column(DateTime, server_default=func.now())
