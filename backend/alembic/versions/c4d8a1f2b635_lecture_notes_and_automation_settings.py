"""lecture notes + per-course automation settings

Revision ID: c4d8a1f2b635
Revises: b7e2f4a9c310
Create Date: 2026-12-07

Guarded with an inspector check: startup create_all() may already have created these
tables on a database that has not run this migration yet.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c4d8a1f2b635'
down_revision: Union[str, None] = 'b7e2f4a9c310'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _missing(name: str) -> bool:
    return name not in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _missing("lecture_notes"):
        op.create_table(
            "lecture_notes",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("course_id", sa.Integer, sa.ForeignKey("courses.id"), nullable=False),
            sa.Column("topic_name", sa.String, nullable=False),
            sa.Column("week_label", sa.String, nullable=True),
            sa.Column("title", sa.String, nullable=False),
            sa.Column("content_json", sa.Text, nullable=False),
            sa.Column("grounded_excerpts", sa.Integer, nullable=False, server_default="0"),
            sa.Column("generated_by_ai", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.Column("status", sa.String, nullable=False, server_default="PendingReview"),
            sa.Column("created_by_teacher_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
            sa.Column("reviewed_by_id", sa.Integer, sa.ForeignKey("users.id"), nullable=True),
            sa.Column("reviewed_at", sa.DateTime, nullable=True),
            sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime, server_default=sa.func.now()),
        )
        op.create_index("ix_lecture_notes_id", "lecture_notes", ["id"])
        op.create_index("ix_lecture_notes_course_id", "lecture_notes", ["course_id"])
        op.create_index("ix_lecture_notes_topic_name", "lecture_notes", ["topic_name"])
        op.create_index("ix_lecture_notes_created_by_teacher_id", "lecture_notes", ["created_by_teacher_id"])
        op.create_index("ix_lecture_notes_reviewed_by_id", "lecture_notes", ["reviewed_by_id"])
    if _missing("course_automation_settings"):
        op.create_table(
            "course_automation_settings",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("course_id", sa.Integer, sa.ForeignKey("courses.id"), nullable=False, unique=True),
            sa.Column("auto_generate", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.Column("content_types_json", sa.Text, nullable=False,
                      server_default='["study_guide", "lecture_notes"]'),
            sa.Column("days_ahead", sa.Integer, nullable=False, server_default="0"),
            sa.Column("last_run_at", sa.DateTime, nullable=True),
            sa.Column("last_run_summary_json", sa.Text, nullable=True),
        )
        op.create_index("ix_course_automation_settings_id", "course_automation_settings", ["id"])
        op.create_index("ix_course_automation_settings_course_id", "course_automation_settings", ["course_id"], unique=True)


def downgrade() -> None:
    op.drop_table("course_automation_settings")
    op.drop_table("lecture_notes")
