"""add outline structure tables (chapters, topics, file segments, job chapters)

Revision ID: a3c1d7e9b201
Revises: 18fc10a83540
Create Date: 2026-11-11

Guarded with an inspector check: the app's startup create_all() may already have
created these tables on a database that has not run this migration yet.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a3c1d7e9b201'
down_revision: Union[str, None] = '18fc10a83540'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _missing(name: str) -> bool:
    return name not in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _missing("outline_chapters"):
        op.create_table(
            "outline_chapters",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("catalog_id", sa.Integer, sa.ForeignKey("course_catalog.id"), nullable=False),
            sa.Column("number", sa.Integer, nullable=False),
            sa.Column("title", sa.String, nullable=False),
            sa.Column("status", sa.String, nullable=False, server_default="Draft"),
            sa.Column("source_file_id", sa.Integer, sa.ForeignKey("uploaded_files.id"), nullable=True),
            sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
            sa.UniqueConstraint("catalog_id", "number", name="uq_outline_chapter_number"),
        )
        op.create_index("ix_outline_chapters_id", "outline_chapters", ["id"])
        op.create_index("ix_outline_chapters_catalog_id", "outline_chapters", ["catalog_id"])
    if _missing("outline_topics"):
        op.create_table(
            "outline_topics",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("chapter_id", sa.Integer, sa.ForeignKey("outline_chapters.id"), nullable=False),
            sa.Column("order_index", sa.Integer, nullable=False, server_default="0"),
            sa.Column("name", sa.String, nullable=False),
        )
        op.create_index("ix_outline_topics_id", "outline_topics", ["id"])
        op.create_index("ix_outline_topics_chapter_id", "outline_topics", ["chapter_id"])
    if _missing("file_chapter_segments"):
        op.create_table(
            "file_chapter_segments",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("file_id", sa.Integer, sa.ForeignKey("uploaded_files.id"), nullable=False),
            sa.Column("chapter_id", sa.Integer, sa.ForeignKey("outline_chapters.id"), nullable=False),
            sa.Column("start_char", sa.Integer, nullable=True),
            sa.Column("end_char", sa.Integer, nullable=True),
            sa.Column("method", sa.String, nullable=False, server_default="pending"),
            sa.Column("complete", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.UniqueConstraint("file_id", "chapter_id", name="uq_file_chapter"),
        )
        op.create_index("ix_file_chapter_segments_id", "file_chapter_segments", ["id"])
        op.create_index("ix_file_chapter_segments_file_id", "file_chapter_segments", ["file_id"])
        op.create_index("ix_file_chapter_segments_chapter_id", "file_chapter_segments", ["chapter_id"])
    if _missing("graph_build_job_chapters"):
        op.create_table(
            "graph_build_job_chapters",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("job_id", sa.Integer, sa.ForeignKey("graph_build_jobs.id"), nullable=False),
            sa.Column("chapter_id", sa.Integer, sa.ForeignKey("outline_chapters.id"), nullable=False),
            sa.UniqueConstraint("job_id", "chapter_id", name="uq_job_chapter"),
        )
        op.create_index("ix_graph_build_job_chapters_id", "graph_build_job_chapters", ["id"])
        op.create_index("ix_graph_build_job_chapters_job_id", "graph_build_job_chapters", ["job_id"])
        op.create_index("ix_graph_build_job_chapters_chapter_id", "graph_build_job_chapters", ["chapter_id"])


def downgrade() -> None:
    for t in ("graph_build_job_chapters", "file_chapter_segments", "outline_topics", "outline_chapters"):
        if not _missing(t):
            op.drop_table(t)
