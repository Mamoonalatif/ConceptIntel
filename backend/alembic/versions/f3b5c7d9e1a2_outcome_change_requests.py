"""outcome change requests (teacher edits to CLO/PLO/GA wait for the owner's approval)

Revision ID: f3b5c7d9e1a2
Revises: e2a4b6c8d0f1
Create Date: 2026-12-19
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'f3b5c7d9e1a2'
down_revision: Union[str, None] = 'e2a4b6c8d0f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "outcome_change_requests" in insp.get_table_names():
        return
    op.create_table(
        "outcome_change_requests",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("action", sa.String, nullable=False),
        sa.Column("target_id", sa.Integer, nullable=True),
        sa.Column("catalog_id", sa.Integer, sa.ForeignKey("course_catalog.id"), nullable=True, index=True),
        sa.Column("program_id", sa.Integer, nullable=True),
        sa.Column("payload", sa.Text, nullable=False, server_default="{}"),
        sa.Column("summary", sa.String, nullable=False, server_default=""),
        sa.Column("requested_by_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False, index=True),
        sa.Column("status", sa.String, nullable=False, server_default="pending", index=True),
        sa.Column("decided_by_id", sa.Integer, sa.ForeignKey("users.id"), nullable=True),
        sa.Column("decided_at", sa.DateTime, nullable=True),
        sa.Column("decision_note", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("outcome_change_requests")
