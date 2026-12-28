"""Passwords, sign-in and the check every request goes through."""

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import session_dependency
from app.models import Business, Membership, User
from app.permissions import can

_COST = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}
_WINDOW_SECONDS, _MAX_FAILURES = 15 * 60, 8
_failures: dict[str, list[float]] = {}
_failures_lock = threading.Lock()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, **_COST).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, expected = stored.split("$")
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_COST).hex()
    return hmac.compare_digest(actual, expected)


_NOBODY = hash_password(secrets.token_hex(16))


def sign_in(session: Session, email: str, password: str) -> User:
    """Finds the user, or raises. The message never says whether the email exists."""
    email = email.strip().lower()
    with _failures_lock:
        recent = [t for t in _failures.get(email, []) if t > time.time() - _WINDOW_SECONDS]
        _failures[email] = recent
        if len(recent) >= _MAX_FAILURES:
            raise HTTPException(429, "Too many attempts. Wait 15 minutes and try again.")
    user = session.scalar(select(User).where(User.email == email))
    if not check_password(password, user.password_hash if user else _NOBODY) or not user:
        with _failures_lock:
            _failures.setdefault(email, []).append(time.time())
        raise HTTPException(401, "That email and password don't match.")
    with _failures_lock:
        _failures.pop(email, None)
    return user


def password_mark(user: User) -> str:
    """Changes with the password, so changing it signs out every other device."""
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


@dataclass
class Member:
    """The signed-in person and the business they are working in."""

    user: User
    business: Business
    role: str

    def can(self, action: str) -> bool:
        return can(self.role, action)


def find_member(request: Request, session: Session) -> Member | None:
    """Reads access from the database each time, so removing someone takes effect at once."""
    user_id = request.session.get("user")
    user = session.get(User, user_id) if user_id else None
    if not user or request.session.get("mark") != password_mark(user):
        return None
    memberships = session.scalars(
        select(Membership).where(Membership.user_id == user.id, Membership.active.is_(True))
    ).all()
    if not memberships:
        return None
    chosen = request.session.get("business")
    membership = next((m for m in memberships if m.business_id == chosen), memberships[0])
    return Member(user, membership.business, membership.role)


def current_member(request: Request, session: Session = Depends(session_dependency)) -> Member:
    member = find_member(request, session)
    if not member:
        raise HTTPException(401, "Sign in to continue.")
    return member


def require(action: str):
    """A dependency that lets a request through only if the role allows the action."""

    def check(member: Member = Depends(current_member)) -> Member:
        if not member.can(action):
            raise HTTPException(403, "Your role doesn't allow this.")
        return member

    return check
