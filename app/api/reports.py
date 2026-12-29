"""The dashboard, exports and scheduled reports."""

import re
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import documents, reports, scheduled
from app.auth import Member, require
from app.db import session_dependency
from app.models import now
from app.money import format_cents

router = APIRouter()
Db = Depends(session_dependency)
MONTH = r"^\d{4}-(0[1-9]|1[0-2])$"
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
