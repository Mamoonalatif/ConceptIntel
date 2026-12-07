"""typed-text assignment submissions (text_body, nullable file columns)

Revision ID: b7e2f4a9c310
Revises: a3c1d7e9b201
Create Date: 2026-12-07

Guarded: the app's startup step may already have applied these changes.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'b7e2f4a9c310'
down_revision: Union[str, None] = 'a3c1d7e9b201'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("assignment_submissions")}
    if "text_body" not in cols:
        op.add_column("assignment_submissions", sa.Column("text_body", sa.Text(), nullable=True))
    op.alter_column("assignment_submissions", "file_url", existing_type=sa.String(), nullable=True)
    op.alter_column("assignment_submissions", "file_filename", existing_type=sa.String(), nullable=True)


def downgrade() -> None:
    # Typed submissions have no file, so the NOT NULL constraints cannot be restored safely.
    op.drop_column("assignment_submissions", "text_body")
