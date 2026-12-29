"""Signing in and out, passwords, and moving between businesses."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import links, team
from app.auth import (
    Member,
    check_password,
    current_member,
    current_user,
    hash_password,
    is_admin,
    open_memberships,
    password_mark,
    sign_in,
)
from app.config import get_settings
from app.db import session_dependency
from app.models import Membership, User

router = APIRouter()
Db = Depends(session_dependency)


class SignIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class SignUp(SignIn):
    business: str = Field(max_length=200)
    kra_pin: str = ""
    name: str = Field(max_length=120)


class NewPassword(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


class ForgotPassword(BaseModel):
    email: str = Field(max_length=254)


class ChosenPassword(BaseModel):
    token: str = Field(max_length=100)
    password: str = Field(max_length=200)


def _start_session(request: Request, user, business_id=None) -> None:
    request.session.clear()
    request.session.update(user=user.id, mark=password_mark(user), business=business_id)


@router.post("/sign-in", tags=["Account"])
def api_sign_in(body: SignIn, request: Request, session: Session = Db):
    user = sign_in(session, body.email, body.password)
    if not session.scalar(open_memberships(user.id).limit(1)) and not is_admin(session, user):
        paused = select(Membership.id).where(
            Membership.user_id == user.id, Membership.active.is_(True)
        )
        if session.scalar(paused.limit(1)):
            raise HTTPException(403, "Your company's workspace is paused. Contact Nexus HK.")
        raise HTTPException(403, "Your access has been removed. Ask the owner to add you again.")
    _start_session(request, user)
    return {"ok": True}


@router.post("/sign-up", tags=["Account"], status_code=201)
def api_sign_up(body: SignUp, request: Request, session: Session = Db):
    if not get_settings().allow_signup:
        raise HTTPException(403, "Sign-up is closed. Ask the business owner to add you.")
    business, user = team.create_business(
        session, body.business, body.kra_pin, body.name, body.email, body.password
    )
    _start_session(request, user, business.id)
    return {"ok": True}


@router.post("/sign-out", tags=["Account"])
def api_sign_out(request: Request):
    request.session.clear()
    return {"ok": True}


@router.post("/password", tags=["Account"])
def api_password(
    body: NewPassword,
    request: Request,
    user: User = Depends(current_user),
    session: Session = Db,
):
    if not check_password(body.current, user.password_hash):
        raise HTTPException(403, "Your current password isn't right.")
    team.check_new_password(body.new)
    user.password_hash = hash_password(body.new)
    session.commit()
    _start_session(request, user, request.session.get("business"))
    return {"ok": True}


@router.post("/forgot-password", tags=["Account"])
def api_forgot_password(body: ForgotPassword, session: Session = Db):
    links.request_reset(session, body.email)
    # The same answer either way, so nobody can find out who has an account.
    return {"ok": True}


@router.post("/choose-password", tags=["Account"])
def api_choose_password(body: ChosenPassword, request: Request, session: Session = Db):
    team.check_new_password(body.password)
    user = links.use(session, body.token, body.password)
    if not user:
        raise HTTPException(410, "This link was already used or has run out. Ask for a new one.")
    _start_session(request, user)
    return {"ok": True}


@router.post("/switch/{business_id}", tags=["Account"])
def api_switch(
    business_id: str,
    request: Request,
    member: Member = Depends(current_member),
    session: Session = Db,
):
    allowed = session.scalar(
        open_memberships(member.user.id).where(Membership.business_id == business_id)
    )
    if not allowed:
        raise HTTPException(404, "Business not found.")
    request.session["business"] = business_id
    return {"ok": True}
