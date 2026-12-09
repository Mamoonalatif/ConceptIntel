"""assistant conversations (chat history threads)

Revision ID: e2a4b6c8d0f1
Revises: d1f3a7b2c940
Create Date: 2026-12-08

Existing messages are grouped into one "Earlier chat" conversation per user so no history is lost.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'e2a4b6c8d0f1'
down_revision: Union[str, None] = 'd1f3a7b2c940'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "chat_conversations" not in insp.get_table_names():
        op.create_table(
            "chat_conversations",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False, index=True),
            sa.Column("title", sa.String, nullable=False, server_default="New chat"),
            sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime, server_default=sa.func.now()),
        )
    cols = [c["name"] for c in insp.get_columns("chat_messages")]
    if "conversation_id" not in cols:
        op.add_column("chat_messages", sa.Column("conversation_id", sa.Integer, sa.ForeignKey("chat_conversations.id"), nullable=True))
        op.create_index("ix_chat_messages_conversation_id", "chat_messages", ["conversation_id"])
    users = [r[0] for r in bind.execute(sa.text("SELECT DISTINCT user_id FROM chat_messages WHERE conversation_id IS NULL"))]
    for uid in users:
        cid = bind.execute(sa.text(
            "INSERT INTO chat_conversations (user_id, title, updated_at) VALUES (:u, 'Earlier chat', "
            "(SELECT MAX(created_at) FROM chat_messages WHERE user_id = :u)) RETURNING id"), {"u": uid}).scalar()
        bind.execute(sa.text("UPDATE chat_messages SET conversation_id = :c WHERE user_id = :u AND conversation_id IS NULL"),
                     {"c": cid, "u": uid})


def downgrade() -> None:
    op.drop_index("ix_chat_messages_conversation_id", table_name="chat_messages")
    op.drop_column("chat_messages", "conversation_id")
    op.drop_table("chat_conversations")
