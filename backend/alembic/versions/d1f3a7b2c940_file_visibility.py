"""per-file visibility to students

Revision ID: d1f3a7b2c940
Revises: c4d8a1f2b635
Create Date: 2026-12-08

Existing files stay visible (backfilled true) so nothing students could see disappears;
new uploads default to hidden until the teacher shares them.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'd1f3a7b2c940'
down_revision: Union[str, None] = 'c4d8a1f2b635'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    cols = [c["name"] for c in sa.inspect(op.get_bind()).get_columns("uploaded_files")]
    if "visible_to_students" not in cols:
        op.add_column("uploaded_files", sa.Column("visible_to_students", sa.Boolean, nullable=False, server_default=sa.true()))
        op.alter_column("uploaded_files", "visible_to_students", server_default=sa.false())


def downgrade() -> None:
    op.drop_column("uploaded_files", "visible_to_students")
