"""rubric templates

Revision ID: a4c6e8f0b2d3
Revises: f3b5c7d9e1a2
Create Date: 2026-12-19
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a4c6e8f0b2d3'
down_revision: Union[str, None] = 'f3b5c7d9e1a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if "rubric_templates" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "rubric_templates",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("teacher_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False, index=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("applies_to", sa.String, nullable=False, server_default="both"),
        sa.Column("criteria_json", sa.Text, nullable=False, server_default="[]"),
        sa.Column("default_for_assignment", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("default_for_quiz", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("rubric_templates")
