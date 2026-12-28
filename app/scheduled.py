"""Reports the owner receives on a schedule: daily, weekly, every two weeks or monthly.

Nothing runs in the background. A report is due once its period has ended, and its figures are
worked out when someone opens it, so a document approved late still lands in the right report.
build() returns plain data, so another way to deliver reports can use it as it is.
"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import Member
from app.checks import FINAL
from app.config import NAIROBI, get_settings
from app.documents import record
from app.models import Business, Document, ReportSchedule, ReportSeen
from app.money import from_cents
from app.reports import NET_TOTAL, NET_VAT, today
from app.tax import next_vat_date

FREQUENCIES = {
    "daily": "Every day",
    "weekly": "Every week",
    "two_weeks": "Every two weeks",
    "monthly": "Every month",
    "off": "Never",
}
UNITS = {"daily": "day", "weekly": "week", "two_weeks": "two weeks", "monthly": "month"}


@dataclass(frozen=True)
class Kind:
    title: str
    about: str
    default: str


KINDS = {
    "spending": Kind("Spending", "What you spent, on what and with whom.", "weekly"),
    "missing": Kind("Missing eTIMS details", "Purchases you may not be able to claim.", "weekly"),
    "vat": Kind("VAT on purchases", "VAT you paid, and how much has full details.", "monthly"),
    "waiting": Kind("Documents waiting", "Uploads that nobody has approved yet.", "weekly"),
}
TWO_WEEKS_FROM = date(2024, 1, 1)  # a Monday
LISTED = 100


@dataclass(frozen=True)
class Span:
    every: str
    first: date
    last: date

    @property
    def before(self) -> "Span":
        return span_of(self.every, self.first - timedelta(days=1))

    @property
    def after(self) -> "Span":
        return span_of(self.every, self.last + timedelta(days=1))

    @property
    def finished(self) -> bool:
        return self.last < today()


def span_of(every: str, day: date) -> Span:
    """The day, week (Monday to Sunday), two weeks or month that a date falls in."""
    if every == "monthly":
        last = monthrange(day.year, day.month)[1]
        return Span(every, day.replace(day=1), day.replace(day=last))
    if every == "daily":
        return Span(every, day, day)
    length = 7 if every == "weekly" else 14
    first = day - timedelta(days=(day - TWO_WEEKS_FROM).days % length)
    return Span(every, first, first + timedelta(days=length - 1))


def latest(every: str) -> Span:
    """The most recent period that has ended."""
    return span_of(every, today()).before


# The schedule, and what each person has opened


@dataclass(frozen=True)
class Choice:
    every: str
    email: bool


def get_schedule(session: Session, business_id: str) -> dict[str, Choice]:
    chosen = {
        row.report: Choice(row.every, row.email)
        for row in session.scalars(
            select(ReportSchedule).where(ReportSchedule.business_id == business_id)
        )
    }
    return {name: chosen.get(name, Choice(kind.default, False)) for name, kind in KINDS.items()}


def set_schedule(session: Session, member: Member, changes: dict) -> None:
    """Takes "spending": "daily" for how often, and "spending_email": True for email."""
    for name, old in get_schedule(session, member.business.id).items():
        new = Choice(changes.get(name, old.every), changes.get(f"{name}_email", old.email))
        if new == old:
            continue
        session.merge(
            ReportSchedule(
                business_id=member.business.id, report=name, every=new.every, email=new.email
            )
        )
        record(
            session,
            member.business.id,
            member.user.name,
            "Setting changed",
            None,
            f"{KINDS[name].title} report",
            _in_words(old),
            _in_words(new),
        )
    session.commit()


def _in_words(choice: Choice) -> str:
    return FREQUENCIES[choice.every] + (", also by email" if choice.email else "")


def mark_seen(session: Session, member: Member, name: str) -> None:
    """Notes that this person has opened the latest report of this kind."""
    every = get_schedule(session, member.business.id)[name].every
    if every == "off":
        return
    key = {"business_id": member.business.id, "user_id": member.user.id, "report": name}
    session.merge(ReportSeen(**key, last=latest(every).last))
    session.commit()


def current_reports(session: Session, business_id: str) -> list[dict]:
    """The latest report of each kind that is switched on. None before the first upload."""
    if not session.scalar(select(Document.id).where(Document.business_id == business_id).limit(1)):
        return []
    current = []
    for name, choice in get_schedule(session, business_id).items():
        if choice.every == "off":
            continue
        span = latest(choice.every)
        current.append(
            {
                "report": name,
                "title": KINDS[name].title,
                "every": choice.every,
                "first": span.first,
                "last": span.last,
                "next": span.after.last + timedelta(days=1),
            }
        )
    return current


def due_reports(session: Session, member: Member) -> list[dict]:
    """The current reports, each marked as new until this person has opened it."""
    seen = dict(
        session.execute(
            select(ReportSeen.report, ReportSeen.last).where(
                ReportSeen.business_id == member.business.id, ReportSeen.user_id == member.user.id
            )
        ).all()
    )
    return [
        r | {"new": r["report"] not in seen or seen[r["report"]] < r["last"]}
        for r in current_reports(session, member.business.id)
    ]


# The reports


def build(session: Session, business: Business, name: str, span: Span) -> dict:
    """One report: a headline, a few figures, ranked lists and the documents behind them."""
    report = {
        "report": name,
        "title": KINDS[name].title,
        "every": span.every,
        "first": span.first,
        "last": span.last,
        "finished": span.finished,
        "compared": None,
        "figures": [],
        "by_day": [],
        "lists": [],
        "notes": [],
    }
    report |= {"spending": _spending, "missing": _missing, "vat": _vat, "waiting": _waiting}[name](
        session, business, span
    )
    return report


def _dated(business: Business, span: Span) -> list:
    return [
        Document.business_id == business.id,
        Document.issue_date >= span.first,
        Document.issue_date <= span.last,
    ]


def _approved(business: Business, span: Span) -> list:
    """The dashboard's rule: approved documents in shillings, on the date they were issued."""
    return [*_dated(business, span), Document.status.in_(FINAL), Document.currency == "KES"]


def _figure(label: str, cents: int) -> dict:
    return {"label": label, "money": True, "value": from_cents(cents)}


def _count(label: str, number: int) -> dict:
    return {"label": label, "money": False, "value": number}


def _ranked(session: Session, title: str, column, amount, filters: list, blank: str) -> dict:
    rows = session.execute(
        select(column, amount, func.count())
        .where(*filters)
        .group_by(column)
        .order_by(amount.desc())
    ).all()
    return {
        "title": title,
        "rows": [
            {"name": name or blank, "total": from_cents(total), "documents": count}
            for name, total, count in rows
        ],
    }


def _listed(session: Session, filters: list) -> list[Document]:
    return list(
        session.scalars(
            select(Document)
            .where(*filters)
            .order_by(Document.issue_date.desc(), Document.supplier_name, Document.number)
            .limit(LISTED)
        )
    )


def _compared(now: int, before: int, span: Span) -> str | None:
    """Only finished periods are compared, because part of a week always looks cheaper."""
    if not span.finished or not (now or before):
        return None
    earlier = f"the {UNITS[span.every]} before"
    if now == before:
        return f"The same as {earlier}."
    word = "more" if now > before else "less"
    return f"KSh {from_cents(abs(now - before)):,.2f} {word} than {earlier}."


def _left_out(session: Session, business: Business, span: Span) -> list[str]:
    """What the totals don't include, so nobody reads them as complete when they aren't."""
    notes = []
    waiting = session.scalar(
        select(func.count()).where(*_dated(business, span), Document.status == "needs_review")
    )
    if waiting:
        verb = "document is" if waiting == 1 else "documents are"
        notes.append(f"{waiting} {verb} waiting for approval and not counted yet.")
    for currency, total, count in session.execute(
        select(Document.currency, NET_TOTAL, func.count())
        .where(*_dated(business, span), Document.status.in_(FINAL), Document.currency != "KES")
        .group_by(Document.currency)
    ):
        plural = "" if count == 1 else "s"
        notes.append(
            f"Also {currency} {from_cents(total):,.2f} on {count} document{plural}, not included."
        )
    return notes


def _spending(session: Session, business: Business, span: Span) -> dict:
    filters = _approved(business, span)
    total, count = session.execute(select(NET_TOTAL, func.count()).where(*filters)).one()
    before = session.scalar(select(NET_TOTAL).where(*_approved(business, span.before)))
    credits = session.scalar(
        select(func.coalesce(func.sum(Document.total), 0)).where(
            *filters, Document.doc_type == "credit_note"
        )
    )
    by_day = dict(
        session.execute(
            select(Document.issue_date, NET_TOTAL).where(*filters).group_by(Document.issue_date)
        ).all()
    )
    days = [span.first + timedelta(days=n) for n in range((span.last - span.first).days + 1)]
    return {
        "headline": _figure("Spent", total),
        "compared": _compared(total, before, span),
        "figures": [
            _figure("Invoices and receipts", total + credits),
            _figure("Less credit notes", -credits),
            _count("Documents", count),
        ],
        "by_day": [{"name": d, "total": from_cents(by_day.get(d, 0))} for d in days if d <= today()]
        if len(days) > 1
        else [],
        "lists": [
            _ranked(
                session, "By supplier", Document.supplier_name, NET_TOTAL, filters, "Not known"
            ),
            _ranked(session, "By category", Document.category, NET_TOTAL, filters, "No category"),
        ],
        "documents": _listed(session, filters),
        "count": count,
        "notes": _left_out(session, business, span),
    }


def _missing(session: Session, business: Business, span: Span) -> dict:
    # Only purchases can support a claim, so credit notes are left out, as on the dashboard.
    purchases = [*_approved(business, span), Document.doc_type != "credit_note"]
    filters = [*purchases, Document.evidence == "missing"]
    total, vat, count = session.execute(
        select(NET_TOTAL, NET_VAT, func.count()).where(*filters)
    ).one()
    everything = session.scalar(select(func.count()).where(*purchases))
    return {
        "headline": _figure("Purchases missing a detail", total),
        "figures": [
            _figure("VAT included", vat),
            _count("Documents missing a detail", count),
            _count("Purchases in all", everything),
        ],
        "lists": [
            _ranked(
                session, "Who to contact", Document.supplier_name, NET_TOTAL, filters, "Not known"
            )
        ],
        "documents": _listed(session, filters),
        "count": count,
        "notes": _left_out(session, business, span),
    }


def _vat(session: Session, business: Business, span: Span) -> dict:
    filters = [*_approved(business, span), Document.vat != 0]
    total, count = session.execute(select(NET_VAT, func.count()).where(*filters)).one()
    before = session.scalar(select(NET_VAT).where(*_approved(business, span.before)))
    missing = session.scalar(
        select(NET_VAT).where(
            *filters, Document.evidence == "missing", Document.doc_type != "credit_note"
        )
    )
    due = next_vat_date(today(), get_settings().vat_due_day)
    days = (due - today()).days
    return {
        "headline": _figure("VAT on purchases", total),
        "compared": _compared(total, before, span),
        "figures": [
            _figure("On purchases missing a detail", missing),
            _count("Documents with VAT", count),
            _count("Days to the next VAT return", days),
        ],
        "lists": [
            _ranked(
                session, "VAT by supplier", Document.supplier_name, NET_VAT, filters, "Not known"
            )
        ],
        "documents": _listed(session, filters),
        "count": count,
        "notes": _left_out(session, business, span),
    }


def _waiting(session: Session, business: Business, span: Span) -> dict:
    start = datetime.combine(span.first, time.min, NAIROBI)
    end = datetime.combine(span.last + timedelta(days=1), time.min, NAIROBI)
    mine = Document.business_id == business.id
    filters = [mine, Document.status == "needs_review", Document.created_at < end]
    count = session.scalar(select(func.count()).where(*filters))
    added = session.scalar(
        select(func.count()).where(mine, Document.created_at >= start, Document.created_at < end)
    )
    approved = session.scalar(
        select(func.count()).where(
            mine,
            Document.status.in_(FINAL),
            Document.approved_at >= start,
            Document.approved_at < end,
        )
    )
    shillings = [*filters, Document.currency == "KES"]
    return {
        "headline": _count("Still waiting for approval", count),
        "figures": [
            _count("Uploaded in this period", added),
            _count("Approved in this period", approved),
            _figure(
                "Total on the documents waiting",
                session.scalar(select(NET_TOTAL).where(*shillings)),
            ),
        ],
        "documents": _listed(session, filters),
        "count": count,
    }
