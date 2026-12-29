"""The pages people see. They only read; every change goes through the API."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import admin, documents, links, reports, scheduled, team
from app.api.documents import full, history
from app.api.reports import ReportName, period_from_query, span_from_query
from app.auth import (
    Member,
    current_member,
    find_member,
    find_user,
    has_joined,
    is_admin,
    open_memberships,
    require,
)
from app.checks import DOC_TYPES, EXCLUSIONS, FINAL, LABELS, evidence_parts
from app.config import NAIROBI, get_settings
from app.db import session_dependency
from app.models import DemoRequest, Document, ManualTiming, Membership, User
from app.money import format_cents
from app.permissions import ROLES
from app.tax import VAT_KINDS, is_kra_link

router = APIRouter(include_in_schema=False)
Db = Depends(session_dependency)
PAGE_SIZE = 50
STATUSES = {
    "queued": "Queued",
    "processing": "Reading",
    "needs_review": "Needs review",
    "approved": "Approved",
    "exported": "Exported",
    "failed": "Failed",
}
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def month_name(text: str) -> str:
    return f"{MONTHS[int(text[5:]) - 1]} {text[:4]}"


def when(value) -> str:
    return (
        "" if not value else f"{day(value.astimezone(NAIROBI))}, {value.astimezone(NAIROBI):%H:%M}"
    )


def day(value) -> str:
    return f"{value.day} {MONTHS[value.month - 1]} {value.year}" if value else ""


def span_name(first: date, last: date) -> str:
    """Such as "21 to 27 Dec 2026", "28 Dec 2026 to 3 Jan 2027" or "Dec 2026"."""
    if first == last:
        return f"{WEEKDAYS[first.weekday()]} {day(first)}"
    if first.day == 1 and first.month == last.month and last.day > 27:
        return month_name(f"{first:%Y-%m}")
    start = day(first)
    if first.year == last.year:
        start = start[:-5]
        if first.month == last.month:
            start = str(first.day)
    return f"{start} to {day(last)}"


def plain(value):
    """Decimals as numbers, for the charts. The page's own text keeps the exact figures."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    return float(value) if isinstance(value, Decimal) else value


templates = Jinja2Templates(Path(__file__).parent / "templates")
templates.env.filters |= {
    "cents": format_cents,
    "money": lambda v: f"{v:,.2f}",
    "whole": lambda v: f"{v:,.0f}",
    "day": day,
    "when": when,
    "month": month_name,
    "plain": plain,
}
templates.env.globals |= {
    "STATUSES": STATUSES,
    "DOC_TYPES": DOC_TYPES,
    "LABELS": LABELS,
    "ROLES": ROLES,
    "VAT_KINDS": VAT_KINDS,
    "FREQUENCIES": scheduled.FREQUENCIES,
    "span_name": span_name,
    "zip": zip,
}


def page(request: Request, name: str, member: Member | None = None, **values):
    return templates.TemplateResponse(request, name, {"member": member, **values})


def error_page(request: Request, status: int, message: str):
    return templates.TemplateResponse(
        request, "error.html", {"member": None, "message": message}, status_code=status
    )


@router.get("/sign-in")
def sign_in_page(request: Request, session: Session = Db):
    if find_member(request, session) or _admin(request, session):
        return RedirectResponse("/", status_code=303)
    return page(request, "sign_in.html", signup=get_settings().allow_signup)


def _admin(request: Request, session: Session) -> bool:
    user = find_user(request, session)
    return bool(user and is_admin(session, user))


@router.get("/forgot-password")
def forgot_password_page(request: Request):
    return page(request, "forgot_password.html", can_email=get_settings().can_email)


@router.get("/choose-password/{token}")
def choose_password_page(token: str, request: Request, session: Session = Db):
    user = links.find(session, token)
    return page(
        request,
        "choose_password.html",
        user=user,
        joined=bool(user and has_joined(user)),
        token=token,
        min_password=team.MIN_PASSWORD,
    )


@router.get("/admin")
def admin_page(
    request: Request,
    request_id: int | None = Query(None, alias="request"),
    _user: User = Depends(admin.current_admin),
    session: Session = Db,
):
    own = find_member(request, session)
    return page(
        request,
        "admin.html",
        companies=admin.companies(session),
        requests=session.scalars(
            select(DemoRequest).order_by(DemoRequest.created_at.desc()).limit(200)
        ).all(),
        prefill=session.get(DemoRequest, request_id) if request_id else None,
        workspace=own.business if own else None,
        can_email=get_settings().can_email,
        min_password=team.MIN_PASSWORD,
    )


@router.get("/sign-up")
def sign_up_page(request: Request):
    if not get_settings().allow_signup:
        return RedirectResponse("/sign-in", status_code=303)
    return page(request, "sign_up.html", min_password=team.MIN_PASSWORD)


@router.get("/")
def dashboard_page(
    request: Request,
    period=Depends(period_from_query),
    session: Session = Db,
):
    member = find_member(request, session)
    if not member and _admin(request, session):
        return RedirectResponse("/admin", status_code=303)
    if not member:
        return page(request, "landing.html", site=get_settings().address)
    if not member.can("dashboard"):
        return RedirectResponse("/documents", status_code=303)
    suppliers, categories = reports.filter_choices(session, member.business.id)
    has_documents = session.scalar(
        select(Document.id).where(Document.business_id == member.business.id).limit(1)
    )
    return page(
        request,
        "dashboard.html",
        member,
        data=reports.dashboard(session, member.business, period),
        period=period,
        suppliers=suppliers,
        categories=categories,
        has_documents=bool(has_documents),
        new_reports=[r for r in scheduled.due_reports(session, member) if r["new"]],
    )


@router.get("/reports")
def reports_page(
    request: Request, member: Member = Depends(require("dashboard")), session: Session = Db
):
    due = scheduled.due_reports(session, member)
    for item in due:
        span = scheduled.Span(item["every"], item["first"], item["last"])
        built = scheduled.build(session, member.business, item["report"], span)
        item |= {"headline": built["headline"], "compared": built["compared"]}
    return page(
        request,
        "reports.html",
        member,
        due=due,
        kinds=scheduled.KINDS,
        can_email=get_settings().can_email,
        schedule=scheduled.get_schedule(session, member.business.id),
    )


@router.get("/reports/{name}")
def report_page(
    name: ReportName,
    request: Request,
    span=Depends(span_from_query),
    member: Member = Depends(require("dashboard")),
    session: Session = Db,
):
    due = {r["report"]: r for r in scheduled.due_reports(session, member)}.get(name)
    return page(
        request,
        "report.html",
        member,
        data=scheduled.build(session, member.business, name, span),
        about=scheduled.KINDS[name].about,
        span=span,
        after=None if span.last >= reports.today() else span.after,
        # Opening the newest scheduled report clears its "New" mark.
        opens_new=bool(
            due and due["new"] and (due["every"], due["last"]) == (span.every, span.last)
        ),
    )


@router.get("/documents")
def documents_page(
    request: Request,
    show: str = "all",
    supplier: str | None = None,
    evidence: str | None = None,
    first: str | None = Query(None, alias="from"),
    last: str | None = Query(None, alias="to"),
    number: int = Query(1, alias="page", ge=1, le=100_000),
    member: Member = Depends(current_member),
    session: Session = Db,
):
    base = select(Document).where(Document.business_id == member.business.id)
    if not member.can("view_all"):
        base = base.where(Document.uploaded_by == member.user.id)
    if supplier:
        base = base.where(Document.supplier_name == supplier)
    if evidence in reports.EVIDENCE:
        base = base.where(Document.evidence == evidence)
        if evidence == "missing":
            base = base.where(Document.doc_type != "credit_note")
    if first:
        base = base.where(Document.issue_month >= first)
    if last:
        base = base.where(Document.issue_month <= last)
    groups = {
        "all": tuple(STATUSES),
        "review": ("needs_review",),
        "approved": FINAL,
        "reading": ("queued", "processing"),
        "failed": ("failed",),
    }
    show = show if show in groups else "all"
    counts = dict(
        session.execute(
            base.with_only_columns(Document.status, func.count()).group_by(Document.status)
        ).all()
    )
    query = base.where(Document.status.in_(groups[show])).order_by(Document.created_at.desc())
    found = session.scalars(query.offset((number - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)).all()
    return page(
        request,
        "documents.html",
        member,
        documents=found[:PAGE_SIZE],
        parts={d.id: evidence_parts(d, member.business) for d in found},
        more=len(found) > PAGE_SIZE,
        number=number,
        show=show,
        counts={name: sum(counts.get(s, 0) for s in group) for name, group in groups.items()},
        supplier=supplier,
        evidence=evidence,
        first=first,
        last=last,
    )


@router.get("/upload")
def upload_page(request: Request, member: Member = Depends(require("upload"))):
    return page(request, "upload.html", member, limit=get_settings().max_upload_mb)


@router.get("/documents/{document_id}")
def document_page(
    document_id: str,
    request: Request,
    member: Member = Depends(current_member),
    session: Session = Db,
):
    document = documents.get_document(session, member, document_id)
    return page(
        request,
        "document.html",
        member,
        document=document,
        data=_json_ready(full(session, member, document)),
        editable=member.can("correct") and document.status == "needs_review",
        suggested=documents.suggested_original(session, document),
        invoices=_supplier_invoices(session, document),
        exclusions=EXCLUSIONS,
        kra_results=documents.KRA_RESULTS,
        kra_link=document.qr_url if is_kra_link(document.qr_url) else None,
        history=history(session, member.business.id, document.id),
        final=document.status in FINAL,
    )


def _json_ready(data: dict) -> dict:
    return {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in data.items()}


def _supplier_invoices(session: Session, document: Document) -> list[Document]:
    """Invoices a credit note could belong to, from the same supplier."""
    if document.supplier_pin:
        same = Document.supplier_pin == document.supplier_pin
    else:
        same = Document.supplier_name == document.supplier_name
    return list(
        session.scalars(
            select(Document)
            .where(
                Document.business_id == document.business_id,
                Document.id != document.id,
                Document.doc_type.in_(("invoice", "receipt")),
                same,
            )
            .order_by(Document.issue_date.desc())
            .limit(100)
        )
    )


@router.get("/suppliers")
def suppliers_page(
    request: Request, member: Member = Depends(require("view_all")), session: Session = Db
):
    groups = reports.suppliers_to_chase(session, member.business)
    return page(request, "suppliers.html", member, groups=groups)


@router.get("/settings")
def settings_page(
    request: Request, member: Member = Depends(current_member), session: Session = Db
):
    timings = session.scalar(
        select(func.count()).where(ManualTiming.business_id == member.business.id)
    )
    others = session.scalars(
        open_memberships(member.user.id).where(Membership.business_id != member.business.id)
    ).all()
    owner = member.can("manage")
    return page(
        request,
        "settings.html",
        member,
        people=team.people(session, member.business.id) if owner else [],
        history=history(session, member.business.id, limit=40) if owner else [],
        timings=timings,
        timings_needed=get_settings().timings_needed,
        others=others,
        admin=is_admin(session, member.user),
        min_password=team.MIN_PASSWORD,
    )
