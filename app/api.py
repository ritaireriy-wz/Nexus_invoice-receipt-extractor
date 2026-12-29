"""The JSON API. The web pages use it for every change, so permissions live in one place."""

import re
from datetime import date
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import documents, links, reports, scheduled, storage, team, worker
from app.auth import (
    Member,
    check_password,
    current_member,
    current_user,
    has_joined,
    hash_password,
    is_admin,
    open_memberships,
    password_mark,
    require,
    sign_in,
)
from app.checks import evidence_parts, refresh, run_checks
from app.config import get_settings
from app.db import session_dependency
from app.extraction import FileProblem
from app.models import Document, HistoryEntry, ManualTiming, Membership, User, now
from app.money import format_cents, format_quantity

router = APIRouter(prefix="/api")
Db = Depends(session_dependency)
MONTH = r"^\d{4}-(0[1-9]|1[0-2])$"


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


class Approval(BaseModel):
    accept_warnings: bool = False
    review_seconds: int | None = None


class KraCheck(BaseModel):
    result: Literal["valid", "not_found", "different"]


Every = Literal["daily", "weekly", "two_weeks", "monthly"]
ReportName = Literal["spending", "missing", "vat", "waiting"]


class Schedule(BaseModel):
    spending: Every | Literal["off"] | None = None
    missing: Every | Literal["off"] | None = None
    vat: Every | Literal["off"] | None = None
    waiting: Every | Literal["off"] | None = None
    spending_email: bool | None = None
    missing_email: bool | None = None
    vat_email: bool | None = None
    waiting_email: bool | None = None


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


def _start_session(request: Request, user, business_id=None) -> None:
    request.session.clear()
    request.session.update(user=user.id, mark=password_mark(user), business=business_id)


# Accounts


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


# Documents


@router.post("/documents", tags=["Documents"], status_code=202)
def upload(
    files: list[UploadFile] = File(),
    member: Member = Depends(require("upload")),
    session: Session = Db,
):
    """Takes one or many files. A bad file is reported and the others carry on."""
    limit = get_settings().max_upload_mb
    results = []
    for file in files:
        name = file.filename or "document"
        try:
            data = file.file.read(limit * 1024 * 1024 + 1)
            if len(data) > limit * 1024 * 1024:
                raise FileProblem(f"This file is larger than {limit} MB.")
            if not data:
                raise FileProblem("This file is empty.")
            document = documents.add_upload(session, member, name, data)
            results.append({"file": name, "id": document.id, "status": document.status})
        except FileProblem as problem:
            session.rollback()
            results.append({"file": name, "error": str(problem)})
    worker.new_work()
    return {"files": results}


@router.get("/documents", tags=["Documents"])
def list_documents(
    status: str | None = None,
    ids: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    member: Member = Depends(current_member),
    session: Session = Db,
):
    query = select(Document).where(Document.business_id == member.business.id)
    if not member.can("view_all"):
        query = query.where(Document.uploaded_by == member.user.id)
    if status:
        query = query.where(Document.status == status)
    if ids is not None:
        query = query.where(Document.id.in_(ids.split(",")[:200]))
    query = query.order_by(Document.created_at.desc()).limit(limit).offset(offset)
    return {"documents": [summary(d) for d in session.scalars(query)]}


def summary(d: Document) -> dict:
    return {
        "id": d.id,
        "file": d.filename,
        "status": d.status,
        "error": d.error if d.status == "failed" else None,
        "doc_type": d.doc_type,
        "supplier_name": d.supplier_name,
        "number": d.number,
        "issue_date": d.issue_date,
        "currency": d.currency,
        "total": format_cents(d.total) or None,
        "evidence": d.evidence,
    }


@router.get("/documents/{document_id}", tags=["Documents"])
def read_document(
    document_id: str, member: Member = Depends(current_member), session: Session = Db
):
    document = documents.get_document(session, member, document_id)
    return full(session, member, document)


def full(session: Session, member: Member, d: Document) -> dict:
    reviewable = d.status not in ("queued", "processing", "failed")
    return summary(d) | {
        "supplier_pin": d.supplier_pin,
        "buyer_pin": d.buyer_pin,
        "due_date": d.due_date,
        "subtotal": format_cents(d.subtotal) or None,
        "discount": format_cents(d.discount) or None,
        "vat": format_cents(d.vat) or None,
        "etims_number": d.etims_number,
        "etims_time": d.etims_time,
        "qr_url": d.qr_url,
        "payment_method": d.payment_method,
        "mpesa_code": d.mpesa_code,
        "category": d.category,
        "original_number": d.original_number,
        "original_id": d.original_id,
        "original_not_held": d.original_not_held,
        "credit_reason": d.credit_reason,
        "exclusion_reason": d.exclusion_reason,
        "kra_result": d.kra_result,
        "line_items": [
            {
                "description": line.description,
                "quantity": format_quantity(line.quantity) or None,
                "unit_price": format_cents(line.unit_price) or None,
                "amount": format_cents(line.amount) or None,
                "vat_kind": line.vat_kind,
            }
            for line in d.lines
        ],
        "evidence_parts": evidence_parts(d, member.business) if reviewable else [],
        "checks": [c.as_dict() for c in run_checks(session, d, member.business)]
        if d.status == "needs_review"
        else [],
    }


@router.patch("/documents/{document_id}", tags=["Documents"])
def correct_document(
    document_id: str,
    changes: dict,
    member: Member = Depends(require("correct")),
    session: Session = Db,
):
    """Send only the fields that change. Every change is kept in the history."""
    document = documents.get_document(session, member, document_id)
    documents.correct(session, member, document, changes)
    return full(session, member, document)


@router.post("/documents/{document_id}/approve", tags=["Documents"])
def approve_document(
    document_id: str,
    body: Approval,
    member: Member = Depends(require("approve")),
    session: Session = Db,
):
    document = documents.get_document(session, member, document_id)
    documents.approve(session, member, document, body.accept_warnings, body.review_seconds)
    following = session.scalar(
        select(Document.id)
        .where(Document.business_id == member.business.id, Document.status == "needs_review")
        .order_by(Document.created_at)
        .limit(1)
    )
    return {"ok": True, "next": following}


@router.post("/documents/{document_id}/reopen", tags=["Documents"])
def reopen_document(
    document_id: str, member: Member = Depends(require("approve")), session: Session = Db
):
    documents.reopen(session, member, documents.get_document(session, member, document_id))
    return {"ok": True}


@router.post("/documents/{document_id}/retry", tags=["Documents"])
def retry_document(
    document_id: str, member: Member = Depends(require("upload")), session: Session = Db
):
    documents.retry(session, member, documents.get_document(session, member, document_id))
    worker.new_work()
    return {"ok": True}


@router.post("/documents/{document_id}/kra-check", tags=["Documents"])
def kra_check(
    document_id: str,
    body: KraCheck,
    member: Member = Depends(require("correct")),
    session: Session = Db,
):
    document = documents.get_document(session, member, document_id)
    documents.record_kra_check(session, member, document, body.result)
    return {"ok": True}


@router.delete("/documents/{document_id}", tags=["Documents"])
def delete_document(
    document_id: str, member: Member = Depends(require("delete")), session: Session = Db
):
    documents.delete(session, member, documents.get_document(session, member, document_id))
    return {"ok": True}


@router.get("/documents/{document_id}/pages/{number}", tags=["Documents"])
def page_image(
    document_id: str, number: int, member: Member = Depends(current_member), session: Session = Db
):
    document = documents.get_document(session, member, document_id)
    if not 1 <= number <= document.pages:
        raise HTTPException(404, "Page not found.")
    headers = {"Cache-Control": "private, max-age=3600"}
    return Response(
        storage.page_image(session, document, number), media_type="image/jpeg", headers=headers
    )


@router.get("/documents/{document_id}/original", tags=["Documents"])
def original_file(
    document_id: str, member: Member = Depends(current_member), session: Session = Db
):
    """Always a download, so nothing inside an uploaded file can run on this site."""
    document = documents.get_document(session, member, document_id)
    return Response(
        storage.original(session, document),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(document.filename)}"},
    )


@router.get("/documents/{document_id}/history", tags=["Documents"])
def document_history(
    document_id: str, member: Member = Depends(current_member), session: Session = Db
):
    documents.get_document(session, member, document_id)
    return {"history": history(session, member.business.id, document_id)}


def history(session: Session, business_id: str, document_id: str | None = None, limit=200):
    query = select(HistoryEntry).where(HistoryEntry.business_id == business_id)
    if document_id:
        query = query.where(HistoryEntry.document_id == document_id)
    return [
        {
            "at": e.at,
            "who": e.user_name,
            "action": e.action,
            "field": e.field,
            "old": e.old,
            "new": e.new,
        }
        for e in session.scalars(query.order_by(HistoryEntry.id.desc()).limit(limit))
    ]


# Figures and exports


def period_from_query(
    first: str | None = Query(None, alias="from", pattern=MONTH),
    last: str | None = Query(None, alias="to", pattern=MONTH),
    supplier: str | None = None,
    category: str | None = None,
) -> reports.Period:
    return reports.make_period(first, last, supplier, category)


@router.get("/dashboard", tags=["Reports"])
def dashboard(
    period=Depends(period_from_query),
    member: Member = Depends(require("dashboard")),
    session: Session = Db,
):
    return reports.dashboard(session, member.business, period)


@router.post("/export", tags=["Reports"])
def export(
    format: Literal["xlsx", "csv"] = "xlsx",
    period=Depends(period_from_query),
    member: Member = Depends(require("export")),
    session: Session = Db,
):
    """Approved documents only. Marks them as exported and notes it in the history."""
    found = reports.export_documents(session, member.business.id, period)
    if not found:
        raise HTTPException(404, "There are no approved documents in this period.")
    content = reports.to_excel(found) if format == "xlsx" else reports.to_csv(found)
    for document in found:
        document.status, document.exported_at = "exported", now()
        documents.record(
            session,
            member.business.id,
            member.user.name,
            "Exported",
            document.id,
            None,
            None,
            format.upper(),
        )
    session.commit()
    slug = re.sub(r"[^a-z0-9]+", "-", member.business.name.lower()).strip("-") or "purchases"
    name = f"{slug}-{period.first}-to-{period.last}.{format}"
    media = {
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "csv": "text/csv; charset=utf-8",
    }[format]
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    return Response(content, media_type=media, headers=headers)


# Reports on a schedule


def span_from_query(
    name: ReportName,
    every: Every | None = None,
    on: date | None = Query(None, ge=date(2000, 1, 1)),
    member: Member = Depends(require("dashboard")),
    session: Session = Db,
) -> scheduled.Span:
    """The period holding the date `on`. Without one, the latest period that has ended."""
    if not every:
        chosen = scheduled.get_schedule(session, member.business.id)[name].every
        every = "weekly" if chosen == "off" else chosen
    if not on:
        return scheduled.latest(every)
    return scheduled.span_of(every, min(on, reports.today()))


@router.get("/reports", tags=["Reports"])
def due_reports(member: Member = Depends(require("dashboard")), session: Session = Db):
    """The latest report of each kind on the business's schedule."""
    return {
        "schedule": scheduled.get_schedule(session, member.business.id),
        "reports": scheduled.due_reports(session, member),
    }


@router.patch("/reports/schedule", tags=["Reports"])
def change_schedule(
    body: Schedule, member: Member = Depends(require("manage")), session: Session = Db
):
    scheduled.set_schedule(session, member, body.model_dump(exclude_none=True))
    return {"ok": True}


@router.get("/reports/{name}", tags=["Reports"])
def report(
    name: ReportName,
    span=Depends(span_from_query),
    member: Member = Depends(require("dashboard")),
    session: Session = Db,
):
    data = scheduled.build(session, member.business, name, span)
    data["documents"] = [
        {
            "id": d.id,
            "supplier_name": d.supplier_name,
            "number": d.number,
            "issue_date": d.issue_date,
            "currency": d.currency,
            "doc_type": d.doc_type,
            "total": format_cents(d.total),
        }
        for d in data["documents"]
    ]
    return data


@router.post("/reports/{name}/seen", tags=["Reports"])
def report_seen(
    name: ReportName, member: Member = Depends(require("dashboard")), session: Session = Db
):
    scheduled.mark_seen(session, member, name)
    return {"ok": True}


# Settings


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
