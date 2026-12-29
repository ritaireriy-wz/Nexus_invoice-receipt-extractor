"""Emails owners the reports they chose. Vercel calls /api/cron/reports once a day.

On your own server, run this every morning instead:  python -m app.mailer

Each report goes to each owner once. A run that is repeated sends nothing twice, and a run that
was missed or failed is made up for by the next one.
"""

import logging
import secrets
import smtplib
import ssl
from datetime import date
from email.message import EmailMessage

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import scheduled
from app.config import get_settings
from app.db import new_session, session_dependency
from app.models import Business, Membership, PausedBusiness, ReportSchedule, ReportSent, User
from app.web.pages import templates

log = logging.getLogger(__name__)
router = APIRouter()
# Addresses set aside for examples, such as those of the sample accounts. Mail to them bounces.
UNREAL = ("example.com", "example.org", "example.net", ".example", ".test", ".invalid", "localhost")


@router.get("/api/cron/reports", include_in_schema=False)
def send_from_cron(authorization: str = Header(""), session: Session = Depends(session_dependency)):
    secret = get_settings().cron_secret
    if not secret or not secrets.compare_digest(
        authorization.encode(), f"Bearer {secret}".encode()
    ):
        raise HTTPException(401, "Not allowed.")
    result = send_due(session)
    if result["failed"]:
        raise HTTPException(502, f"{result['failed']} emails could not be sent. See the log.")
    return result


def send_due(session: Session) -> dict:
    """Sends each owner one email holding every chosen report they haven't been sent yet."""
    result = {"sent": 0, "failed": 0}
    if not get_settings().can_email:
        log.warning("Email isn't set up, so no reports were sent.")
        return result
    chosen: dict[str, set[str]] = {}
    for row in session.scalars(_emailed_schedules()):
        chosen.setdefault(row.business_id, set()).add(row.report)
    for business_id, names in chosen.items():
        business = session.get(Business, business_id)
        due = [r for r in scheduled.current_reports(session, business_id) if r["report"] in names]
        built: dict[str, dict] = {}
        for owner in _owners(session, business_id):
            claimed = [r for r in due if _claim(session, business_id, owner.id, r)]
            if not claimed:
                continue
            try:
                for item in claimed:
                    name = item["report"]
                    if name not in built:
                        span = scheduled.Span(item["every"], item["first"], item["last"])
                        built[name] = scheduled.build(session, business, name, span)
                send(compose(business, owner, [built[r["report"]] for r in claimed]))
                result["sent"] += 1
            except (OSError, smtplib.SMTPException):
                log.exception("A report email could not be sent")
                result["failed"] += 1
                for item in claimed:
                    _release(session, business_id, owner.id, item)
    return result


def _emailed_schedules():
    return select(ReportSchedule).where(
        ReportSchedule.email.is_(True),
        ReportSchedule.business_id.not_in(select(PausedBusiness.business_id)),
    )


def _owners(session: Session, business_id: str) -> list[User]:
    people = session.scalars(
        select(User)
        .join(Membership, Membership.user_id == User.id)
        .where(
            Membership.business_id == business_id,
            Membership.role == "owner",
            Membership.active.is_(True),
        )
    )
    return [p for p in people if p.password_hash and not p.email.lower().endswith(UNREAL)]


def _mine(business_id: str, user_id: str, name: str) -> list:
    return [
        ReportSent.business_id == business_id,
        ReportSent.user_id == user_id,
        ReportSent.report == name,
    ]


def _claim(session: Session, business_id: str, user_id: str, item: dict) -> bool:
    """Notes the report as sent before sending it, so two runs at once can't both send it."""
    mine = _mine(business_id, user_id, item["report"])
    item["before"] = session.scalar(select(ReportSent.last).where(*mine))
    if item["before"] is None:
        values = {"business_id": business_id, "user_id": user_id, "report": item["report"]}
        try:
            session.execute(insert(ReportSent).values(**values, last=item["last"]))
        except IntegrityError:
            session.rollback()
            return False
        session.commit()
        return True
    done = session.execute(
        update(ReportSent).where(*mine, ReportSent.last < item["last"]).values(last=item["last"])
    )
    session.commit()
    return done.rowcount == 1


def _release(session: Session, business_id: str, user_id: str, item: dict) -> None:
    mine = _mine(business_id, user_id, item["report"])
    before: date | None = item["before"]
    if before is None:
        session.execute(delete(ReportSent).where(*mine))
    else:
        session.execute(update(ReportSent).where(*mine).values(last=before))
    session.commit()


def compose(business: Business, owner: User, reports: list[dict]) -> EmailMessage:
    settings = get_settings()
    span_name = templates.env.globals["span_name"]
    values = {
        "business": business,
        "owner": owner,
        "reports": reports,
        "site": settings.address,
        "links": [
            f"{settings.address}/reports/{r['report']}?every={r['every']}&on={r['first']}"
            for r in reports
        ],
    }
    message = EmailMessage()
    if len(reports) == 1:
        subject = f"{reports[0]['title']}, {span_name(reports[0]['first'], reports[0]['last'])}"
    else:
        subject = f"{len(reports)} reports: {', '.join(r['title'] for r in reports)}"
    message["Subject"] = f"{' '.join(business.name.split())}: {subject}"
    message["From"] = settings.mail_from or settings.smtp_user
    message["To"] = owner.email
    message.set_content(templates.env.get_template("email.txt").render(values))
    message.add_alternative(templates.env.get_template("email.html").render(values), subtype="html")
    return message


def send(message: EmailMessage) -> None:
    settings = get_settings()
    # Without this, Python would accept any certificate and could hand over the password.
    checked = ssl.create_default_context()
    if settings.smtp_port == 465:
        server = smtplib.SMTP_SSL(settings.smtp_host, 465, timeout=30, context=checked)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30)
    with server:
        if settings.smtp_port != 465:
            server.starttls(context=checked)
        server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(message)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    with new_session() as session:
        result = send_due(session)
    print(f"Sent {result['sent']} emails. {result['failed']} failed.")


if __name__ == "__main__":
    main()
