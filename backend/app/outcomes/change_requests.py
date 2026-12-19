"""Edits to CLOs, PLOs and GAs, with an approval step for people who do not own them.

Who owns what:
  CLO  - the course coordinator of that subject (also a program coordinator or admin)
  PLO  - the program coordinator of that program (or admin)
  GA   - admin
A teacher (or anyone else on staff) can propose a change to any of them. It waits as "pending" until an owner
approves it, and is only then written to the database and the graph. An owner's own change is applied at once.
"""
import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.routes import get_current_user
from app.auth.routes.dependencies import (
    _is_course_coordinator, _is_program_coordinator, resolve_catalog_ids, resolve_program_ids,
)
from app.database.connection import get_db
from app.database.models import (
    CLO, PLO, CLOPLOMap, ConceptCLOMap, GraduateAttribute, OutcomeChangeRequest, User,
)
from app.outcomes import services

router = APIRouter(prefix="/outcomes", tags=["Outcomes (CLO/PLO/GA)"])

KINDS = {"clo": {"create", "update", "delete", "set_plos"}, "plo": {"update"}, "ga": {"update"}}


class ChangeRequestCreate(BaseModel):
    kind: str
    action: str
    target_id: Optional[int] = None
    catalog_id: Optional[int] = None  # the subject the teacher was working in (needed for CLO create)
    payload: Dict[str, Any] = {}


class DecisionIn(BaseModel):
    approve: bool
    note: Optional[str] = None


class ChangeRequestOut(BaseModel):
    id: int
    kind: str
    action: str
    target_id: Optional[int]
    catalog_id: Optional[int]
    payload: Dict[str, Any]
    summary: str
    status: str
    requested_by_id: int
    requested_by_name: str
    decided_by_name: Optional[str] = None
    decision_note: Optional[str] = None
    created_at: Optional[datetime] = None
    decided_at: Optional[datetime] = None
    can_decide: bool = False
    # What the changed fields said before (for a pending request: right now; for a decided one: at the moment it was decided).
    before: Dict[str, Any] = {}


def can_manage_catalog(db: Session, user: User, catalog_id: Optional[int]) -> bool:
    """May this person change the CLOs of this subject without asking anyone?"""
    if user.role.lower() == "admin" or _is_program_coordinator(user):
        return True
    if _is_course_coordinator(user) and catalog_id is not None:
        ids = resolve_catalog_ids(db, user)
        return ids is None or catalog_id in ids
    return False


def can_manage_plo(db: Session, user: User, program_id: Optional[int]) -> bool:
    if user.role.lower() == "admin":
        return True
    if _is_program_coordinator(user):
        ids = resolve_program_ids(db, user)
        return ids is None or program_id in ids
    return False


def can_manage_request(db: Session, user: User, req: OutcomeChangeRequest) -> bool:
    if req.kind == "clo":
        return can_manage_catalog(db, user, req.catalog_id)
    if req.kind == "plo":
        return can_manage_plo(db, user, req.program_id)
    return user.role.lower() == "admin"  # ga


def _target_label(db: Session, kind: str, target_id: Optional[int]) -> str:
    model = {"clo": CLO, "plo": PLO, "ga": GraduateAttribute}[kind]
    row = db.query(model).filter(model.id == target_id).first() if target_id else None
    return row.code if row else kind.upper()


FIELDS = ("code", "title", "description")


def _current(db: Session, kind: str, target_id: Optional[int], keys) -> Dict[str, Any]:
    """The present values of the fields a request wants to change."""
    model = {"clo": CLO, "plo": PLO, "ga": GraduateAttribute}[kind]
    row = db.query(model).filter(model.id == target_id).first() if target_id else None
    return {k: getattr(row, k, None) or "" for k in keys if k in FIELDS} if row else {}


def _apply(db: Session, req: OutcomeChangeRequest, actor: User) -> None:
    """Write an approved change to Postgres, then mirror it into Neo4j (best effort, like every other outcome edit)."""
    p = json.loads(req.payload or "{}")
    # Remember what it said before, so the history can show before and after once the row has changed.
    req.payload = json.dumps({**p, "_before": _current(db, req.kind, req.target_id, p.keys())})
    try:
        if req.kind == "clo":
            if req.action == "create":
                if db.query(CLO).filter(CLO.catalog_id == req.catalog_id, CLO.code == p["code"]).first():
                    raise HTTPException(400, f"CLO code '{p['code']}' already exists for this course.")
                clo = CLO(catalog_id=req.catalog_id, code=p["code"], title=p["title"],
                          description=p.get("description"), created_by_id=req.requested_by_id)
                db.add(clo)
                db.flush()
                for pid in p.get("plo_ids") or []:
                    db.add(CLOPLOMap(clo_id=clo.id, plo_id=pid))
                db.commit()
                req.target_id = clo.id
                services.sync_clo_node(clo.id, clo.catalog_id, clo.code, clo.title, clo.description or "")
                if p.get("plo_ids"):
                    services.sync_clo_plo_links(clo.id, p["plo_ids"])
                return
            clo = db.query(CLO).filter(CLO.id == req.target_id).first()
            if not clo:
                raise HTTPException(404, "That CLO no longer exists.")
            if req.action == "update":
                new_code = p.get("code", clo.code)
                if new_code != clo.code and db.query(CLO).filter(CLO.catalog_id == clo.catalog_id, CLO.code == new_code).first():
                    raise HTTPException(400, f"CLO code '{new_code}' already exists for this course.")
                clo.code, clo.title = new_code, p.get("title", clo.title)
                if "description" in p:
                    clo.description = p["description"]
                db.commit()
                services.sync_clo_node(clo.id, clo.catalog_id, clo.code, clo.title, clo.description or "")
            elif req.action == "set_plos":
                db.query(CLOPLOMap).filter(CLOPLOMap.clo_id == clo.id).delete()
                for pid in p.get("plo_ids") or []:
                    db.add(CLOPLOMap(clo_id=clo.id, plo_id=pid))
                db.commit()
                services.sync_clo_plo_links(clo.id, p.get("plo_ids") or [])
            elif req.action == "delete":
                db.query(CLOPLOMap).filter(CLOPLOMap.clo_id == clo.id).delete()
                db.query(ConceptCLOMap).filter(ConceptCLOMap.clo_id == clo.id).delete()
                db.delete(clo)
                db.commit()
                services.delete_clo_node(req.target_id)
        elif req.kind == "plo":
            plo = db.query(PLO).filter(PLO.id == req.target_id).first()
            if not plo:
                raise HTTPException(404, "That PLO no longer exists.")
            new_code = p.get("code", plo.code)
            if new_code != plo.code and db.query(PLO).filter(PLO.program_id == plo.program_id, PLO.code == new_code).first():
                raise HTTPException(400, f"PLO code '{new_code}' already exists for this program.")
            plo.code, plo.title = new_code, p.get("title", plo.title)
            if "description" in p:
                plo.description = p["description"]
            db.commit()
            services.sync_plo_node(plo.id, plo.program_id, plo.code, plo.title, plo.description or "")
        elif req.kind == "ga":
            ga = db.query(GraduateAttribute).filter(GraduateAttribute.id == req.target_id).first()
            if not ga:
                raise HTTPException(404, "That graduate attribute no longer exists.")
            ga.title = p.get("title", ga.title)
            if "description" in p:
                ga.description = p["description"]
            db.commit()
            services.sync_ga_node(ga.id, ga.code, ga.title, ga.description or "")
    except HTTPException:
        db.rollback()
        raise
    except KeyError as e:
        db.rollback()
        raise HTTPException(400, f"Missing field {e} in the change.")
    except Exception as e:  # the database write succeeded above; only the graph mirror can land here
        print(f"Warning: outcome change {req.id} applied but graph sync failed: {e}")


def _to_out(db: Session, req: OutcomeChangeRequest, viewer: User) -> ChangeRequestOut:
    names = {u.id: u.full_name for u in db.query(User).filter(User.id.in_([i for i in (req.requested_by_id, req.decided_by_id) if i])).all()}
    payload = json.loads(req.payload or "{}")
    before = payload.pop("_before", None)
    if before is None:
        before = _current(db, req.kind, req.target_id, payload.keys()) if req.status == "pending" else {}
    return ChangeRequestOut(
        id=req.id, kind=req.kind, action=req.action, target_id=req.target_id, catalog_id=req.catalog_id, before=before,
        payload=payload, summary=req.summary, status=req.status,
        requested_by_id=req.requested_by_id, requested_by_name=names.get(req.requested_by_id, "Unknown"),
        decided_by_name=names.get(req.decided_by_id), decision_note=req.decision_note,
        created_at=req.created_at, decided_at=req.decided_at,
        can_decide=req.status == "pending" and can_manage_request(db, viewer, req),
    )


@router.post("/change-requests", response_model=ChangeRequestOut, status_code=status.HTTP_201_CREATED)
def submit_change(body: ChangeRequestCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Propose (or, for the owner, make) a change to a CLO, PLO or GA."""
    if user.role.lower() == "student":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Students cannot change learning outcomes.")
    if body.kind not in KINDS or body.action not in KINDS[body.kind]:
        raise HTTPException(400, "Unknown kind or action.")
    if body.action != "create" and body.target_id is None:
        raise HTTPException(400, "target_id is required.")

    catalog_id, program_id = body.catalog_id, None
    if body.kind == "clo" and body.target_id:
        clo = db.query(CLO).filter(CLO.id == body.target_id).first()
        if not clo:
            raise HTTPException(404, "CLO not found.")
        catalog_id = clo.catalog_id
    if body.kind == "clo" and body.action == "create":
        if not catalog_id or not body.payload.get("code") or not body.payload.get("title"):
            raise HTTPException(400, "A new CLO needs catalog_id, code and title.")
    if body.kind == "plo":
        plo = db.query(PLO).filter(PLO.id == body.target_id).first()
        if not plo:
            raise HTTPException(404, "PLO not found.")
        program_id = plo.program_id
    if body.kind == "ga" and not db.query(GraduateAttribute).filter(GraduateAttribute.id == body.target_id).first():
        raise HTTPException(404, "Graduate attribute not found.")

    changed = ", ".join(k for k in body.payload if k != "plo_ids") or "links"
    label = body.payload.get("code") if body.action == "create" else _target_label(db, body.kind, body.target_id)
    verb = {"create": "Add", "update": f"Change {changed} of", "delete": "Delete", "set_plos": "Change the PLO links of"}[body.action]
    req = OutcomeChangeRequest(
        kind=body.kind, action=body.action, target_id=body.target_id, catalog_id=catalog_id, program_id=program_id,
        payload=json.dumps(body.payload), summary=f"{verb} {body.kind.upper()} {label}",
        requested_by_id=user.id, status="pending",
    )
    db.add(req)
    db.flush()
    if can_manage_request(db, user, req):  # the owner: no one to ask
        req.status, req.decided_by_id, req.decided_at = "approved", user.id, datetime.utcnow()
        db.commit()
        _apply(db, req, user)
        db.commit()
    else:
        db.commit()
    db.refresh(req)
    return _to_out(db, req, user)


@router.get("/change-requests", response_model=List[ChangeRequestOut])
def list_changes(catalog_id: Optional[int] = None, status_filter: Optional[str] = None,
                 db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The requests this person made, plus every request they are allowed to decide."""
    if user.role.lower() == "student":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Students cannot see change requests.")
    q = db.query(OutcomeChangeRequest)
    if catalog_id is not None:
        q = q.filter(OutcomeChangeRequest.catalog_id == catalog_id)
    if status_filter:
        q = q.filter(OutcomeChangeRequest.status == status_filter)
    rows = q.order_by(OutcomeChangeRequest.created_at.desc(), OutcomeChangeRequest.id.desc()).limit(100).all()
    return [_to_out(db, r, user) for r in rows if r.requested_by_id == user.id or can_manage_request(db, user, r)]


@router.post("/change-requests/{request_id}/decision", response_model=ChangeRequestOut)
def decide_change(request_id: int, body: DecisionIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    req = db.query(OutcomeChangeRequest).filter(OutcomeChangeRequest.id == request_id).first()
    if not req:
        raise HTTPException(404, "Request not found.")
    if req.status != "pending":
        raise HTTPException(400, f"This request was already {req.status}.")
    if not can_manage_request(db, user, req):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the owner of this outcome can decide the request.")
    req.status = "approved" if body.approve else "rejected"
    req.decided_by_id, req.decided_at, req.decision_note = user.id, datetime.utcnow(), body.note
    if body.approve:
        _apply(db, req, user)
    db.commit()
    db.refresh(req)
    return _to_out(db, req, user)
