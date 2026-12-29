"""Demo requests from the landing page. Each one is kept, and emailed when email is set up.

To read them all:  python -m app.demo
"""

import logging
import smtplib
from datetime import timedelta
from email.message import EmailMessage
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import mailer
from app.config import NAIROBI, get_settings
from app.db import new_session, session_dependency
from app.models import DemoRequest, now
from app.team import clean_email, clean_name

log = logging.getLogger(__name__)
router = APIRouter()
# Anyone can fill in the form, so stop a script from filling the database.
DAILY_LIMIT = 100


class NewDemoRequest(BaseModel):
    name: str = Field(max_length=120)
    company: str = Field(max_length=120)
    email: str = Field(max_length=254)
    phone: str = Field("", max_length=40)
    invoices: Literal["", "Under 50", "50 to 200", "200 to 500", "Over 500"] = ""
    # Hidden from people. Only scripts that fill in every box give it a value.
    website: str = Field("", max_length=500)


@router.post("/api/demo-requests", tags=["Landing page"], status_code=201)
def request_demo(body: NewDemoRequest, session: Session = Depends(session_dependency)):
    if body.website:
        return {"ok": True}
    values = {
        "name": clean_name(body.name, "your name"),
        "company": clean_name(body.company, "your company's name"),
        "email": clean_email(body.email),
        "phone": " ".join(body.phone.split()) or None,
        "invoices": body.invoices or None,
    }
    today = select(DemoRequest).where(DemoRequest.created_at > now() - timedelta(days=1))
    again = session.scalars(today.where(DemoRequest.email == values["email"])).first()
    if again:
        # Someone correcting a detail. Keep the newest answers without a second email.
        for name, value in values.items():
            setattr(again, name, value)
        session.commit()
        return {"ok": True}
    if session.scalar(select(func.count()).select_from(today.subquery())) >= DAILY_LIMIT:
        raise HTTPException(429, "We can't take more requests today. Try again tomorrow.")
    saved = DemoRequest(**values)
    session.add(saved)
    session.commit()
    _tell(saved)
    return {"ok": True}


def _tell(request: DemoRequest) -> None:
    """Emails the request. It is already saved, so a failure here loses nothing."""
    settings = get_settings()
    if not settings.can_email:
        log.warning("A demo was requested. Email isn't set up, so read it with python -m app.demo")
        return
    message = EmailMessage()
    message["Subject"] = f"Demo request from {request.company}"
    message["From"] = settings.mail_from or settings.smtp_user
    message["To"] = settings.demo_requests_to or settings.smtp_user
    message.set_content(describe(request))
    try:
        mailer.send(message)
    except (OSError, smtplib.SMTPException):
        log.exception("A demo request was saved but could not be emailed")


def describe(request: DemoRequest) -> str:
    return "\n".join(
        [
            f"Name: {request.name}",
            f"Company: {request.company}",
            f"Email: {request.email}",
            f"Phone: {request.phone or 'not given'}",
            f"Invoices a month: {request.invoices or 'not given'}",
            f"Sent: {request.created_at.astimezone(NAIROBI):%d %b %Y, %H:%M} in Nairobi",
        ]
    )


def main() -> None:
    with new_session() as session:
        found = session.scalars(select(DemoRequest).order_by(DemoRequest.created_at.desc())).all()
    print("\n\n".join(describe(r) for r in found) or "No demo requests yet.")


if __name__ == "__main__":
    main()
