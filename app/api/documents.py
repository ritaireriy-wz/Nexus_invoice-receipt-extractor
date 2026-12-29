"""Uploading, reading, correcting and approving documents."""

from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import documents, storage, worker
from app.auth import Member, current_member, require
from app.checks import evidence_parts, run_checks
from app.config import get_settings
from app.db import session_dependency
from app.extraction import FileProblem
from app.models import Document, HistoryEntry
from app.money import format_cents, format_quantity

router = APIRouter()
Db = Depends(session_dependency)


class Approval(BaseModel):
    accept_warnings: bool = False
    review_seconds: int | None = None


class KraCheck(BaseModel):
    result: Literal["valid", "not_found", "different"]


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
