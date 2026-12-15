"""Uploaded course files and the RAG chunk store (pgvector), plus chapter outline structures extracted from files."""
from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, Text, Boolean, UniqueConstraint, Index, func
from sqlalchemy.orm import relationship
from pgvector.sqlalchemy import Vector
from app.config import settings
from app.database.connection import Base

class UploadedFile(Base):
    """A teacher-uploaded course file (PDF, slides, image...) whose content feeds the concept graph and RAG."""
    __tablename__ = "uploaded_files"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), index=True, nullable=False)
    teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    filename = Column(String, nullable=False)
    file_url = Column(String, nullable=False)  # Path relative to local upload folder or Supabase URL
    file_type = Column(String, nullable=False)  # "pdf", "docx", "pptx", "txt", "jpg", "jpeg", "png"
    file_size = Column(Integer, nullable=False)  # Size in bytes
    status = Column(String, default="Uploaded")  # "Uploaded", "Processing", "Completed", "Failed"
    extracted_text = Column(Text, nullable=True)  # Cleaned raw text content (OCR'd if scanned/image)
    used_ocr = Column(Boolean, default=False, nullable=False)  # True if OCR fallback was used to extract text
    # Added after this table shipped, so nullable with a default rather than NOT NULL -
    # backfilled to "material" for existing rows by scripts/add_material_kind_column.py.
    # "material" = lecture content that gets chunked and embedded for retrieval.
    # "outline"  = the course outline/syllabus. Deliberately NOT embedded: it is a
    #              table of contents, so its chunks match almost every query and
    #              crowd genuine explanatory passages out of the top-k. It is passed
    #              to the model as structured context instead (see
    #              app/content_processing/pipeline_service.py).
    material_kind = Column(String, nullable=False, default="material")  # "material" | "outline"
    # Tracks RAG ingestion (chunk/embed) separately from `status` above, which only
    # reflects text extraction. A file can be status="Completed" (text extracted
    # fine) while rag_status="Failed" (embedding/chunking blew up) - previously that
    # failure was invisible outside a server log. See app/upload/routes.py -
    # process_uploaded_file_task and app/rag/pipeline.py.
    # "Pending"  - extraction hasn't finished yet, or RAG hasn't run yet.
    # "Completed" - chunked and embedded successfully (0 chunks from empty/junk text
    #               still counts as a completed run, not a failure).
    # "Failed"   - process_file_for_rag raised; see rag_error for the message.
    # "Skipped"  - material_kind="outline": deliberately never embedded, by design.
    rag_status = Column(String, nullable=False, default="Pending")
    rag_error = Column(Text, nullable=True)  # Set only when rag_status="Failed"
    # Teacher's choice: is this file visible to enrolled students (Files tab, class stream,
    # download, lecture-source links)? Existing rows were backfilled True; new uploads default
    # to hidden until the teacher shares them.
    visible_to_students = Column(Boolean, nullable=False, default=False, server_default="false")
    created_at = Column(DateTime, server_default=func.now())

    # Relationships
    course = relationship("Course", back_populates="uploaded_files")
    teacher = relationship("User", back_populates="uploaded_files")
    chunks = relationship("ContentChunk", back_populates="file", cascade="all, delete-orphan")

class ContentChunk(Base):
    """A single retrievable unit for RAG: either a text passage, a whole table, or an
    image caption. Embedding is a real pgvector column (Supabase has the `vector`
    extension available - enable it once via Dashboard > Database > Extensions), so
    nearest-neighbor search runs as a SQL query (see app/rag/retrieval.py) instead of
    pulling every chunk into Python - correct at any scale, and can take an ivfflat/
    hnsw index later with no query changes if a course ever accumulates thousands of
    chunks."""
    __tablename__ = "content_chunks"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    file_id = Column(Integer, ForeignKey("uploaded_files.id"), nullable=False, index=True)
    chunk_index = Column(Integer, nullable=False)
    text = Column(Text, nullable=False)
    # Width is taken from settings.EMBEDDING_DIM rather than a literal so the column
    # and the embedding model can never silently drift apart (they previously could:
    # the model name lived in app/rag/embeddings.py and the 384 was hardcoded here).
    # Changing EMBEDDING_DIM does NOT migrate an existing database - create_all()
    # never alters a live column - so it must be paired with
    # `python scripts/reembed_content_chunks.py`.
    embedding = Column(Vector(settings.EMBEDDING_DIM), nullable=False)
    token_count = Column(Integer, nullable=False)
    # SHA-256 of the normalized chunk text - lets reprocessing skip re-embedding
    # identical chunks (e.g. a teacher re-uploading the same slide deck).
    chunk_hash = Column(String, nullable=False, index=True)
    section_heading = Column(String, nullable=True)  # nearest heading/slide title, for context
    source_type = Column(String, nullable=False, default="text")  # "text" | "table" | "image_caption"
    page_number = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    course = relationship("Course")
    file = relationship("UploadedFile", back_populates="chunks")

class OutlineChapter(Base):
    """One chapter of the university's outline. `status`: "Draft" until a teacher
    approves the parsed outline, then "Approved" - concept generation requires Approved."""
    __tablename__ = "outline_chapters"
    __table_args__ = (UniqueConstraint("catalog_id", "number", name="uq_outline_chapter_number"),)

    id = Column(Integer, primary_key=True, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), nullable=False, index=True)
    number = Column(Integer, nullable=False)       # 1-based position in the outline
    title = Column(String, nullable=False)
    status = Column(String, nullable=False, default="Draft")  # "Draft" | "Approved"
    source_file_id = Column(Integer, ForeignKey("uploaded_files.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    topics = relationship(
        "OutlineTopic", back_populates="chapter",
        cascade="all, delete-orphan", order_by="OutlineTopic.order_index",
    )

class OutlineTopic(Base):
    """One topic listed under a chapter in the outline (a heading, not yet a concept)."""
    __tablename__ = "outline_topics"

    id = Column(Integer, primary_key=True, index=True)
    chapter_id = Column(Integer, ForeignKey("outline_chapters.id"), nullable=False, index=True)
    order_index = Column(Integer, nullable=False, default=0)
    name = Column(String, nullable=False)

    chapter = relationship("OutlineChapter", back_populates="topics")

class FileChapterSegment(Base):
    """Which chapter(s) an uploaded material file covers, and where each one sits in
    its extracted text. Rows are created when the teacher declares the chapters at
    upload time (start/end NULL), then filled in by the segmenter, which tracks which
    chapter it is currently in while it scans the text. `complete` records that the
    teacher confirmed the file holds the WHOLE chapter - concepts are only generated
    from complete chapters."""
    __tablename__ = "file_chapter_segments"
    # One row per (file, chapter) normally; a chapter mapped onto several NON-adjacent chapters of a whole book has one
    # row per range (so this is an index, not a unique constraint - main.py drops the old constraint on startup).
    __table_args__ = (Index("ix_file_chapter", "file_id", "chapter_id"),)

    id = Column(Integer, primary_key=True, index=True)
    file_id = Column(Integer, ForeignKey("uploaded_files.id"), nullable=False, index=True)
    chapter_id = Column(Integer, ForeignKey("outline_chapters.id"), nullable=False, index=True)
    start_char = Column(Integer, nullable=True)
    end_char = Column(Integer, nullable=True)
    # "pending" (declared, not segmented) | "heading" (boundary found by a heading) |
    # "whole_file" (only chapter declared, so the file is the chapter) | "unresolved"
    # (declared but its start was not found - the teacher must fix it)
    method = Column(String, nullable=False, default="pending")
    complete = Column(Boolean, nullable=False, default=True)

class LectureNote(Base):
    """AI-drafted lecture notes for ONE schedule topic (teacher automation pipeline).

    Same review gate as GeneratedContent: created as "PendingReview" and invisible to
    students until a teacher approves it. content_json shape:
    {"key_points": [str], "clo_codes": [str], "activity": {"title", "description",
    "duration_minutes"}, "questions": [str]}  (5-8 questions to ask students).
    """
    __tablename__ = "lecture_notes"

    id = Column(Integer, primary_key=True, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    topic_name = Column(String, nullable=False, index=True)
    week_label = Column(String, nullable=True)
    title = Column(String, nullable=False)
    content_json = Column(Text, nullable=False)
    grounded_excerpts = Column(Integer, nullable=False, default=0)
    generated_by_ai = Column(Boolean, nullable=False, default=True)
    status = Column(String, nullable=False, default="PendingReview")  # "PendingReview" | "Approved" | "Rejected"
    created_by_teacher_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    reviewed_by_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
