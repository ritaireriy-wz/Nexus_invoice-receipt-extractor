"""The business's details and its people."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import documents, links, team
from app.auth import Member, has_joined, require
from app.checks import refresh
from app.db import session_dependency
from app.models import Document, ManualTiming

router = APIRouter()
Db = Depends(session_dependency)


class NewPerson(BaseModel):
    name: str = Field(max_length=120)
    email: str = Field(max_length=254)
    role: str


class RoleChange(BaseModel):
    role: str


class BusinessChanges(BaseModel):
    name: str | None = Field(None, max_length=200)
    kra_pin: str | None = None
    separate_approver: bool | None = None
    categories: list[str] | None = Field(None, max_length=60)


class Timing(BaseModel):
    seconds: int = Field(ge=5, le=3600)


@router.patch("/business", tags=["Settings"])
def change_business(
    body: BusinessChanges, member: Member = Depends(require("manage")), session: Session = Db
):
    business = member.business

    def change(name: str, label: str, value) -> None:
        old = getattr(business, name)
        if old != value:
            setattr(business, name, value)
            documents.record(
                session, business.id, member.user.name, "Setting changed", None, label, old, value
            )

    if body.name is not None and body.name.strip():
        change("name", "Business name", " ".join(body.name.split()))
    if body.separate_approver is not None:
        change("separate_approver", "Different person approves", body.separate_approver)
    if body.categories is not None:
        cleaned = [" ".join(c.split())[:80] for c in body.categories]
        change("categories", "Expense categories", list(dict.fromkeys(c for c in cleaned if c)))
    if body.kra_pin is not None:
        change("kra_pin", "Business KRA PIN", team.read_pin(body.kra_pin))
        # The PIN decides which documents carry the right buyer details.
        for document in session.scalars(
            select(Document).where(Document.business_id == business.id)
        ):
            refresh(document, business)
    session.commit()
    return {"ok": True}


@router.post("/timings", tags=["Settings"], status_code=201)
def add_timing(body: Timing, member: Member = Depends(require("correct")), session: Session = Db):
    """Records how long one document took to type in by hand."""
    session.add(ManualTiming(business_id=member.business.id, seconds=body.seconds))
    documents.record(
        session,
        member.business.id,
        member.user.name,
        "Timed by hand",
        None,
        None,
        None,
        f"{body.seconds} seconds",
    )
    session.commit()
    return {"ok": True}


@router.post("/people", tags=["Settings"], status_code=201)
def add_person(body: NewPerson, member: Member = Depends(require("manage")), session: Session = Db):
    user = team.add_person(session, member, body.name, body.email, body.role)
    if has_joined(user):
        return {
            "message": f"{user.email} already had an account and can now open this business. "
            "Let them know."
        }
    return links.offer(session, user, member.business.name)


@router.post("/people/{membership_id}/invite", tags=["Settings"])
def invite_again(
    membership_id: str, member: Member = Depends(require("manage")), session: Session = Db
):
    return team.invite_again(session, member, membership_id)


@router.patch("/people/{membership_id}", tags=["Settings"])
def change_role(
    membership_id: str,
    body: RoleChange,
    member: Member = Depends(require("manage")),
    session: Session = Db,
):
    team.change_role(session, member, membership_id, body.role)
    return {"ok": True}


@router.delete("/people/{membership_id}", tags=["Settings"])
def remove_person(
    membership_id: str, member: Member = Depends(require("manage")), session: Session = Db
):
    team.remove_person(session, member, membership_id)
    return {"ok": True}
