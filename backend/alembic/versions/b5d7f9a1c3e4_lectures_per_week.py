"""lectures per week on automation settings

Revision ID: b5d7f9a1c3e4
Revises: a4c6e8f0b2d3
Create Date: 2026-12-19
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'b5d7f9a1c3e4'
down_revision: Union[str, None] = 'a4c6e8f0b2d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    cols = [c["name"] for c in sa.inspect(op.get_bind()).get_columns("course_automation_settings")]
    if "lectures_per_week" not in cols:
        op.add_column("course_automation_settings", sa.Column("lectures_per_week", sa.Integer, nullable=False, server_default="2"))


def downgrade() -> None:
    op.drop_column("course_automation_settings", "lectures_per_week")
