"""Running Nexus HK: creating, pausing and reopening each company's workspace.

An admin sees who is using the app and how much, but not the documents inside a workspace.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import links, team
from app.auth import find_user, has_joined, hash_password, is_admin
from app.db import session_dependency
from app.documents import record
from app.models import (
    Admin,
    Business,
    DemoRequest,
    Document,
    Membership,
    PausedBusiness,
    User,
)

router = APIRouter(prefix="/api/admin", tags=["Admin"])
Db = Depends(session_dependency)


def current_admin(request: Request, session: Session = Db) -> User:
    user = find_user(request, session)
    if not user:
        raise HTTPException(401, "Sign in to continue.")
    if not is_admin(session, user):
        raise HTTPException(403, "Only Nexus HK admins can do this.")
    return user


class NewCompany(BaseModel):
    company: str = Field(max_length=200)
    kra_pin: str = Field("", max_length=20)
    name: str = Field(max_length=120)
    email: str = Field(max_length=254)


@router.post("/companies", status_code=201)
def create_company(body: NewCompany, admin: User = Depends(current_admin), session: Session = Db):
    business, owner = team.new_workspace(
        session, body.company, body.kra_pin, body.name, body.email, admin.name
    )
    if has_joined(owner):
        return {
            "message": f"{business.name} is ready. {owner.email} already has an account, so they "
            "can open it by signing in."
        }
    return links.offer(session, owner, business.name)


def _business(session: Session, business_id: str) -> Business:
    business = session.get(Business, business_id)
    if not business:
        raise HTTPException(404, "Company not found.")
    return business


@router.post("/companies/{business_id}/pause")
def pause(business_id: str, admin: User = Depends(current_admin), session: Session = Db):
    business = _business(session, business_id)
    if not session.get(PausedBusiness, business.id):
        session.add(PausedBusiness(business_id=business.id))
        record(session, business.id, admin.name, "Workspace paused")
        session.commit()
    return {"ok": True}


@router.post("/companies/{business_id}/reopen")
def reopen(business_id: str, admin: User = Depends(current_admin), session: Session = Db):
    business = _business(session, business_id)
    paused = session.get(PausedBusiness, business.id)
    if paused:
        session.delete(paused)
        record(session, business.id, admin.name, "Workspace reopened")
        session.commit()
    return {"ok": True}


@router.post("/companies/{business_id}/owners/{user_id}/link")
def send_owner_link(
    business_id: str, user_id: str, admin: User = Depends(current_admin), session: Session = Db
):
    """A new invitation, or a password reset for an owner who is locked out."""
    business = _business(session, business_id)
    owner = session.scalar(
        select(User)
        .join(Membership, Membership.user_id == User.id)
        .where(
            Membership.business_id == business.id,
            Membership.user_id == user_id,
            Membership.role == "owner",
            Membership.active.is_(True),
        )
    )
    if not owner:
        raise HTTPException(404, "That person isn't an owner of this company.")
    result = links.offer(session, owner, business.name)
    record(session, business.id, admin.name, "Sign-in link sent", None, owner.name)
    session.commit()
    return result


@router.delete("/demo-requests/{request_id}")
def delete_demo_request(
    request_id: int, _admin: User = Depends(current_admin), session: Session = Db
):
    found = session.get(DemoRequest, request_id)
    if not found:
        raise HTTPException(404, "Request not found.")
    session.delete(found)
    session.commit()
    return {"ok": True}


def companies(session: Session) -> list[dict]:
    """Every workspace, newest first, with its owners and how much it is used."""
    people = dict(
        session.execute(
            select(Membership.business_id, func.count())
            .where(Membership.active.is_(True))
            .group_by(Membership.business_id)
        ).all()
    )
    used = {
        business_id: (count, last)
        for business_id, count, last in session.execute(
            select(Document.business_id, func.count(), func.max(Document.created_at)).group_by(
                Document.business_id
            )
        )
    }
    owners: dict[str, list[dict]] = {}
    for business_id, user in session.execute(
        select(Membership.business_id, User)
        .join(User, Membership.user_id == User.id)
        .where(Membership.role == "owner", Membership.active.is_(True))
        .order_by(User.name)
    ):
        owners.setdefault(business_id, []).append({"user": user, "joined": has_joined(user)})
    paused = set(session.scalars(select(PausedBusiness.business_id)))
    return [
        {
            "business": business,
            "people": people.get(business.id, 0),
            "documents": used.get(business.id, (0, None))[0],
            "last_upload": used.get(business.id, (0, None))[1],
            "owners": owners.get(business.id, []),
            "paused": business.id in paused,
        }
        for business in session.scalars(select(Business).order_by(Business.created_at.desc()))
    ]


def make_admin(session: Session, email: str, password: str) -> bool:
    """Gives an address the admin role, once. Returns whether anything changed.

    If the address already has an account, its password is replaced too: whoever made that account
    may not be the person who holds the server's settings.
    """
    email = team.clean_email(email)
    user = session.scalar(select(User).where(User.email == email))
    if user and is_admin(session, user):
        return False
    team.check_new_password(password)
    if not user:
        user = User(name="Nexus HK", email=email, password_hash="")
        session.add(user)
    user.password_hash = hash_password(password)
    session.flush()
    session.add(Admin(user_id=user.id))
    session.commit()
    return True
