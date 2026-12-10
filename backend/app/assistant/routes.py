# AI assistant chat routes (mounted at /assistant): list, send and clear the signed-in user's chat history.
import logging
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import ChatConversation, ChatMessage, User
from app.assistant.schemas import ChatMessageCreate, ChatMessageResponse, ConversationOut
from app.assistant.services import generate_assistant_reply, FALLBACK_MESSAGE
from app.auth.routes import get_current_user

logger = logging.getLogger("conceptintel.assistant")

# One ongoing chat thread per user; every route needs a logged-in user.
router = APIRouter(prefix="/assistant", tags=["AI Assistant"])


# UI→API: AssistantPage.tsx · "New chat" button (openConversation) → assistantService.getMessages
@router.get("/messages", response_model=List[ChatMessageResponse])
def list_messages(
    limit: int = Query(default=50, ge=1, le=200),
    conversation_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Oldest-first page of the current user's single ongoing assistant thread
    (most recent `limit` messages)."""
    q = db.query(ChatMessage).filter(ChatMessage.user_id == current_user.id)
    if conversation_id is not None:
        q = q.filter(ChatMessage.conversation_id == conversation_id)
    messages = (
        q.order_by(ChatMessage.created_at.desc())
        .limit(limit)
        .all()
    )
    return list(reversed(messages))


# UI→API: AssistantPage.tsx · "Send" button (handleSend) → assistantService.sendMessage
@router.post("/messages", response_model=ChatMessageResponse, status_code=status.HTTP_201_CREATED)
def send_message(
    payload: ChatMessageCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Stores the user's message, calls the configured AI provider for a reply
    (graceful offline fallback if unconfigured/failing), stores the assistant's
    reply, and returns it. generate_assistant_reply() itself never raises, but
    this wraps the whole thing anyway so a DB hiccup can't turn into the
    frontend's generic "something went wrong" error either - the user should
    always get an actual reply bubble, even the offline fallback text."""
    try:
        conversation = None
        if payload.conversation_id is not None:
            conversation = db.query(ChatConversation).filter(
                ChatConversation.id == payload.conversation_id, ChatConversation.user_id == current_user.id).first()
        if conversation is None:
            # No (or unknown) chat given: start a new one, titled from the first question.
            title = " ".join(payload.content.split())
            conversation = ChatConversation(user_id=current_user.id, title=(title[:50] + ("..." if len(title) > 50 else "")) or "New chat")
            db.add(conversation)
            db.commit()
            db.refresh(conversation)

        history = (
            db.query(ChatMessage)
            .filter(ChatMessage.user_id == current_user.id, ChatMessage.conversation_id == conversation.id)
            .order_by(ChatMessage.created_at.asc())
            .all()
        )

        user_message = ChatMessage(user_id=current_user.id, role="user", content=payload.content, conversation_id=conversation.id)
        db.add(user_message)
        db.commit()
        db.refresh(user_message)

        sources: list = []
        reply_content = generate_assistant_reply(db, current_user, history, payload.content, sources_out=sources, course_id=payload.course_id)

        assistant_message = ChatMessage(user_id=current_user.id, role="assistant", content=reply_content, conversation_id=conversation.id)
        db.add(assistant_message)
        conversation.updated_at = func.now()
        db.commit()
        db.refresh(assistant_message)

        response = ChatMessageResponse.model_validate(assistant_message)
        response.sources = sources
        response.conversation_id = conversation.id
        return response
    except Exception as e:
        logger.error(f"send_message failed unexpectedly: {str(e)}")
        db.rollback()
        # Still return a real ChatMessageResponse shape rather than raising -
        # not persisted, since we can't trust the session state after a rollback,
        # but the user sees a coherent reply instead of a broken error bubble.
        from datetime import datetime
        return ChatMessageResponse(
            id=-1, role="assistant", content=FALLBACK_MESSAGE, created_at=datetime.utcnow(),
        )


@router.delete("/messages", status_code=status.HTTP_204_NO_CONTENT)
def clear_messages(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Clears the current user's chat history - a "new conversation" action."""
    db.query(ChatMessage).filter(ChatMessage.user_id == current_user.id).delete(synchronize_session=False)
    db.query(ChatConversation).filter(ChatConversation.user_id == current_user.id).delete(synchronize_session=False)
    db.commit()
    return None


# UI→API: AssistantPage.tsx · "New chat" button (openConversation) → assistantService.getConversations
# UI→API: AssistantPage.tsx · refreshConversations() → assistantService.getConversations
@router.get("/conversations", response_model=List[ConversationOut])
def list_conversations(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The user's saved chats, most recently used first (the history sidebar)."""
    return (
        db.query(ChatConversation)
        .filter(ChatConversation.user_id == current_user.id)
        .order_by(ChatConversation.updated_at.desc(), ChatConversation.id.desc())
        .limit(100)
        .all()
    )


# UI→API: AssistantPage.tsx · "Delete chat" button (handleDeleteConversation) → assistantService.deleteConversation
@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(
    conversation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Deletes one saved chat and its messages (only the owner's)."""
    conv = db.query(ChatConversation).filter(
        ChatConversation.id == conversation_id, ChatConversation.user_id == current_user.id).first()
    if not conv:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    db.query(ChatMessage).filter(ChatMessage.conversation_id == conv.id).delete(synchronize_session=False)
    db.delete(conv)
    db.commit()
    return None
