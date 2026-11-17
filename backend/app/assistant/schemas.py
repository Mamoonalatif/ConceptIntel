# Pydantic models for the assistant chat API.
from datetime import datetime
from typing import List
from pydantic import BaseModel, Field


# Incoming user message (1 to 4000 characters).
class ChatMessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


# One piece of course material the reply was grounded on (RAG source).
class ChatSource(BaseModel):
    citation: str
    score: float


# A stored chat message returned to the client. `sources` is only filled on the
# live reply to a new message (not stored, so it is empty in the history list).
class ChatMessageResponse(BaseModel):
    id: int
    role: str
    content: str
    created_at: datetime
    sources: List[ChatSource] = Field(default_factory=list)

    class Config:
        from_attributes = True
