"""auto merge rule on automation settings

Revision ID: c6e8a0b2d4f5
Revises: b5d7f9a1c3e4
Create Date: 2026-12-19
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c6e8a0b2d4f5'
down_revision: Union[str, None] = 'b5d7f9a1c3e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    cols = [c["name"] for c in sa.inspect(op.get_bind()).get_columns("course_automation_settings")]
    if "auto_merge" not in cols:
        op.add_column("course_automation_settings", sa.Column("auto_merge", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("course_automation_settings", "auto_merge")
