"""Links that let someone choose a password: invitations for new people, and password resets."""

import hashlib
import logging
import secrets
import smtplib
from datetime import timedelta
from email.message import EmailMessage

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.auth import has_joined, hash_password
from app.config import get_settings
from app.models import AccountLink, User, now

log = logging.getLogger(__name__)
INVITATION, RESET = timedelta(days=7), timedelta(hours=1)
# Someone pressing the button again, or a stranger pressing it for them, sends no second email.
RESET_PAUSE = timedelta(minutes=5)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def can_email(user: User) -> bool:
    from app.mailer import UNREAL

    return get_settings().can_email and not user.email.endswith(UNREAL)


def _new_link(session: Session, user: User, lasts: timedelta) -> str:
    """Replaces any earlier link, so only the newest one works."""
    token = secrets.token_urlsafe(32)
    session.execute(delete(AccountLink).where(AccountLink.user_id == user.id))
    session.add(AccountLink(user_id=user.id, token_hash=_hash(token), expires_at=now() + lasts))
    session.commit()
    return f"{get_settings().address}/choose-password/{token}"


def offer(session: Session, user: User, workspace: str) -> dict:
    """Sends a link for joining, or for a new password if they have joined already.

    The link itself is returned only when it can't be emailed, for the sender to pass on.
    """
    joined = has_joined(user)
    link = _new_link(session, user, RESET if joined else INVITATION)
    lasts = "1 hour" if joined else "7 days"
    if not can_email(user):
        return {
            "message": f"Send this link to {user.name} yourself. It works once, for {lasts}.",
            "link": link,
        }
    if _email(session, user, link, workspace):
        return {"message": f"We emailed a link to {user.email}. It works once, for {lasts}."}
    return {"message": f"The email to {user.email} could not be sent. Try again in a few minutes."}


def request_reset(session: Session, email: str) -> None:
    """Emails a reset link if the account exists. The caller must not say whether it does."""
    user = session.scalar(select(User).where(User.email == email.strip().lower()))
    if not user or not can_email(user):
        return
    # Someone whose invitation ran out can get a new one here. It goes to the same inbox.
    lasts = RESET if has_joined(user) else INVITATION
    recent = session.scalar(
        select(AccountLink.id).where(
            AccountLink.user_id == user.id, AccountLink.created_at > now() - RESET_PAUSE
        )
    )
    if not recent:
        _email(session, user, _new_link(session, user, lasts), "")


def find(session: Session, token: str) -> User | None:
    found = session.scalar(
        select(AccountLink).where(
            AccountLink.token_hash == _hash(token), AccountLink.expires_at > now()
        )
    )
    return session.get(User, found.user_id) if found else None


def use(session: Session, token: str, password: str) -> User | None:
    """Sets the password and spends the link. Two uses at once can't both succeed."""
    user = find(session, token)
    if not user:
        return None
    spent = session.execute(delete(AccountLink).where(AccountLink.token_hash == _hash(token)))
    if spent.rowcount != 1:
        session.rollback()
        return None
    user.password_hash = hash_password(password)
    session.commit()
    return user


def _email(session: Session, user: User, link: str, workspace: str) -> bool:
    from app import mailer

    settings = get_settings()
    values = {"user": user, "link": link, "workspace": workspace, "joined": has_joined(user)}
    message = EmailMessage()
    if values["joined"]:
        message["Subject"] = "Choose a new password for Nexus HK"
    else:
        message["Subject"] = f"Join {' '.join(workspace.split()) or 'your company'} on Nexus HK"
    message["From"] = settings.mail_from or settings.smtp_user
    message["To"] = user.email
    template = mailer.templates.env.get_template
    message.set_content(template("account_email.txt").render(values))
    message.add_alternative(template("account_email.html").render(values), subtype="html")
    try:
        mailer.send(message)
    except (OSError, smtplib.SMTPException):
        log.exception("An account email could not be sent")
        # Let them ask again straight away.
        session.execute(delete(AccountLink).where(AccountLink.user_id == user.id))
        session.commit()
        return False
    return True
