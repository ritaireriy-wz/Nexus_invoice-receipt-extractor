"""Businesses and the people in them."""

import re
import secrets

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import Member, hash_password
from app.documents import DEFAULT_CATEGORIES, record
from app.models import Business, Membership, User
from app.permissions import ROLES
from app.tax import valid_pin

MIN_PASSWORD = 10


def clean_email(text: str) -> str:
    email = text.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 254:
        raise HTTPException(422, "Enter a full email address.")
    return email


def clean_name(text: str, what: str) -> str:
    name = " ".join(text.split())[:120]
    if not name:
        raise HTTPException(422, f"Enter {what}.")
    return name


def check_new_password(password: str) -> None:
    if not MIN_PASSWORD <= len(password) <= 200:
        raise HTTPException(422, f"Use a password of at least {MIN_PASSWORD} characters.")


def read_pin(text: str | None) -> str | None:
    pin = (text or "").upper().replace(" ", "")
    if pin and not valid_pin(pin):
        raise HTTPException(422, "A KRA PIN has one letter, nine digits and one letter.")
    return pin or None


def create_business(
    session: Session, business_name: str, pin: str | None, name: str, email: str, password: str
) -> tuple[Business, User]:
    email = clean_email(email)
    check_new_password(password)
    if session.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "That email already has an account. Sign in instead.")
    business = Business(
        name=clean_name(business_name, "the business name"),
        kra_pin=read_pin(pin),
        categories=list(DEFAULT_CATEGORIES),
    )
    user = User(
        name=clean_name(name, "your name"), email=email, password_hash=hash_password(password)
    )
    session.add_all([business, user])
    session.flush()
    session.add(Membership(business_id=business.id, user_id=user.id, role="owner"))
    record(session, business.id, user.name, "Business created")
    session.commit()
    return business, user


def people(session: Session, business_id: str) -> list[Membership]:
    return list(
        session.scalars(
            select(Membership)
            .join(User)
            .where(Membership.business_id == business_id, Membership.active.is_(True))
            .order_by(User.name)
        )
    )


def add_person(session: Session, member: Member, name: str, email: str, role: str) -> str | None:
    """Adds someone. Returns a first password when a new account was made for them."""
    if role not in ROLES:
        raise HTTPException(422, "Choose a role from the list.")
    email = clean_email(email)
    user = session.scalar(select(User).where(User.email == email))
    password = None
    if user is None:
        password = secrets.token_urlsafe(12)
        user = User(
            name=clean_name(name, "their name"), email=email, password_hash=hash_password(password)
        )
        session.add(user)
        session.flush()
    membership = session.scalar(
        select(Membership).where(
            Membership.business_id == member.business.id, Membership.user_id == user.id
        )
    )
    if membership and membership.active:
        raise HTTPException(409, "That person already has access.")
    if membership:
        membership.active, membership.role = True, role
    else:
        session.add(Membership(business_id=member.business.id, user_id=user.id, role=role))
    record(
        session,
        member.business.id,
        member.user.name,
        "Person added",
        None,
        user.name,
        None,
        ROLES[role],
    )
    session.commit()
    return password


def _membership(session: Session, member: Member, membership_id: str) -> Membership:
    membership = session.get(Membership, membership_id)
    if not membership or membership.business_id != member.business.id or not membership.active:
        raise HTTPException(404, "That person doesn't have access.")
    return membership


def _keep_one_owner(session: Session, membership: Membership) -> None:
    # Lock the business so two owners can't remove each other at the same moment.
    session.execute(
        select(Business.id).where(Business.id == membership.business_id).with_for_update()
    )
    owners = session.scalar(
        select(func.count()).where(
            Membership.business_id == membership.business_id,
            Membership.role == "owner",
            Membership.active.is_(True),
        )
    )
    if membership.role == "owner" and owners <= 1:
        raise HTTPException(
            409, "A business needs at least one owner. Make someone else an owner first."
        )


def change_role(session: Session, member: Member, membership_id: str, role: str) -> None:
    membership = _membership(session, member, membership_id)
    if role not in ROLES:
        raise HTTPException(422, "Choose a role from the list.")
    if role == membership.role:
        return
    _keep_one_owner(session, membership)
    record(
        session,
        member.business.id,
        member.user.name,
        "Role changed",
        None,
        membership.user.name,
        ROLES[membership.role],
        ROLES[role],
    )
    membership.role = role
    session.commit()


def remove_person(session: Session, member: Member, membership_id: str) -> None:
    membership = _membership(session, member, membership_id)
    _keep_one_owner(session, membership)
    record(
        session,
        member.business.id,
        member.user.name,
        "Access removed",
        None,
        membership.user.name,
        ROLES[membership.role],
    )
    membership.active = False
    session.commit()
