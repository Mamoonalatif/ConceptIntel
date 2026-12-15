# Notification endpoints: list, unread badge count, mark read, mark all read, and delete. All are scoped
# to the logged-in user's own notifications.
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.database.connection import get_db
from app.database.models import Notification, User
from app.notifications.schemas import (
    NotificationResponse,
    NotificationListResponse,
    UnreadCountResponse,
    BulkActionResponse,
)
from app.auth.routes import get_current_user

router = APIRouter(prefix="/notifications", tags=["Notifications"])


# GET /notifications - paginated list (see docstring).
# UI→API: NotificationBell.tsx · fetchList() → notificationService.list
# UI→API: NotificationBell.tsx · pollForNew() → notificationService.list
@router.get("", response_model=NotificationListResponse)
def list_notifications(
    unread_only: bool = False,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Paginated, newest-first list of the current user's own notifications. Scoped
    strictly to current_user.id - there is no admin "view any user's notifications"
    path, these are private by design."""
    # Both counts in ONE statement (this used to be two separate COUNT queries plus the page query - three
    # round trips to a remote database on every poll), and no page query at all when there is nothing to show.
    total_all, unread_count = db.query(
        func.count(Notification.id),
        func.count(Notification.id).filter(Notification.is_read == False),  # noqa: E712
    ).filter(Notification.user_id == current_user.id).one()
    total = unread_count if unread_only else total_all
    if total == 0 or offset >= total:
        return NotificationListResponse(items=[], unread_count=unread_count, total=total)

    items_query = db.query(Notification).filter(Notification.user_id == current_user.id)
    if unread_only:
        items_query = items_query.filter(Notification.is_read == False)  # noqa: E712
    items = items_query.order_by(Notification.created_at.desc()).offset(offset).limit(limit).all()
    return NotificationListResponse(items=items, unread_count=unread_count, total=total)


# GET /notifications/unread-count - badge count (see docstring).
@router.get("/unread-count", response_model=UnreadCountResponse)
def get_unread_count(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lightweight endpoint meant for frequent polling (badge count) without paying
    for the full list query every time."""
    count = (
        db.query(Notification)
        .filter(Notification.user_id == current_user.id, Notification.is_read == False)  # noqa: E712
        .count()
    )
    return UnreadCountResponse(unread_count=count)


# Fetches a notification only if it belongs to this user, otherwise 404.
def _get_owned_notification(db: Session, notification_id: int, user_id: int) -> Notification:
    notif = (
        db.query(Notification)
        .filter(Notification.id == notification_id, Notification.user_id == user_id)
        .first()
    )
    if not notif:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return notif


# PATCH /notifications/{id}/read - marks one notification read and stamps read_at.
# UI→API: NotificationBell.tsx · handleItemClick() → notificationService.markRead
@router.patch("/{notification_id}/read", response_model=NotificationResponse)
def mark_read(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    notif = _get_owned_notification(db, notification_id, current_user.id)
    if not notif.is_read:
        notif.is_read = True
        notif.read_at = datetime.utcnow()
        db.commit()
        db.refresh(notif)
    return notif


# POST /notifications/read-all - marks all of the user's unread notifications read in one query.
# UI→API: NotificationBell.tsx · "Mark all read" button (handleMarkAllRead) → notificationService.markAllRead
@router.post("/read-all", response_model=BulkActionResponse)
def mark_all_read(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    updated = (
        db.query(Notification)
        .filter(Notification.user_id == current_user.id, Notification.is_read == False)  # noqa: E712
        .update({"is_read": True, "read_at": datetime.utcnow()}, synchronize_session=False)
    )
    db.commit()
    return BulkActionResponse(updated=updated)


# DELETE /notifications/read - (see docstring).
# UI→API: NotificationBell.tsx · "Clear" button (handleClearRead) → notificationService.clearRead
@router.delete("/read", response_model=BulkActionResponse)
def clear_read_notifications(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Bulk-delete every already-read notification for the current user - lets the
    bell dropdown offer a "Clear read" cleanup action instead of the list growing
    unbounded forever."""
    deleted = (
        db.query(Notification)
        .filter(Notification.user_id == current_user.id, Notification.is_read == True)  # noqa: E712
        .delete(synchronize_session=False)
    )
    db.commit()
    return BulkActionResponse(deleted=deleted)


# DELETE /notifications/{id} - deletes one notification.
# UI→API: NotificationBell.tsx · "Delete" button (handleDelete) → notificationService.remove
@router.delete("/{notification_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_notification(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    notif = _get_owned_notification(db, notification_id, current_user.id)
    db.delete(notif)
    db.commit()
    return None
