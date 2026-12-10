"""AI assistant chat conversations and messages."""
from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, Text, func
from sqlalchemy.orm import relationship
from app.database.connection import Base

class ChatConversation(Base):
    """One saved assistant chat thread (the sidebar list of past chats)."""
    __tablename__ = "chat_conversations"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    title = Column(String, nullable=False, default="New chat", server_default="New chat")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

class ChatMessage(Base):
    """A single message in a user's ongoing AI assistant conversation (the
    "Gemini"-style sidebar chat, OpenAI-backed - see app/assistant/). One
    continuous thread per user for this first pass, not scoped per-course."""
    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    role = Column(String, nullable=False)  # "user" | "assistant"
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    conversation_id = Column(Integer, ForeignKey("chat_conversations.id"), nullable=True, index=True)

    user = relationship("User")
