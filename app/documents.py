"""Everything that happens to a document: upload, processing, correction and approval."""

import hashlib
import json
import logging
from io import BytesIO
from pathlib import PurePath

from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import storage
from app.auth import Member
from app.checks import (
    DATE_FIELDS,
    DOC_TYPES,
    EXCLUSIONS,
    FINAL,
    LABELS,
    MONEY_FIELDS,
    TEXT_FIELDS,
    apply_extraction,
    clean_text,
    find_original,
    plain,
    refresh,
    run_checks,
)
from app.config import get_settings
from app.extraction import get_extractor, render_pages, sniff_type
from app.extraction.reader import read_file
from app.models import Business, Document, HistoryEntry, LineItem, now
from app.money import format_cents, format_quantity, to_cents, to_date, to_thousandths
from app.tax import VAT_KINDS

log = logging.getLogger(__name__)

DEFAULT_CATEGORIES = [
    "Stock for sale",
    "Office supplies",
    "Fuel",
    "Transport",
    "Rent",
    "Utilities",
    "Repairs and maintenance",
    "Security",
    "Professional fees",
    "Other",
]


def record(
    session: Session,
    business_id: str,
    who: str,
    action: str,
    document_id=None,
    field=None,
    old=None,
    new=None,
):
    session.add(
        HistoryEntry(
            business_id=business_id,
            document_id=document_id,
            user_name=who,
            action=action,
            field=field,
            old=None if old is None else str(old),
            new=None if new is None else str(new),
        )
    )


# Upload


def add_upload(session: Session, member: Member, filename: str, data: bytes) -> Document:
    """Checks and stores one file. Raises FileProblem if it can't be used."""
    settings = get_settings()
    extension = sniff_type(data)
    pages = render_pages(data, extension, settings.max_pages)
    document = Document(
        business_id=member.business.id,
        uploaded_by=member.user.id,
        filename=(PurePath(filename.replace("\\", "/")).name or "document")[:255],
        extension=extension,
        sha256=hashlib.sha256(data).hexdigest(),
        pages=len(pages),
    )
    session.add(document)
    session.flush()
    # The file is stored before the record is committed, so a queued document always has one.
    storage.save(session, document, data, pages)
    record(session, member.business.id, member.user.name, "Uploaded", document.id)
    session.commit()
    return document


# Processing


def claim_next(session: Session) -> Document | None:
    """Takes the oldest queued document. Safe with several workers running."""
    while True:
        document_id = session.scalar(
            select(Document.id)
            .where(Document.status == "queued")
            .order_by(Document.created_at)
            .limit(1)
        )
        if document_id is None:
            return None
        claimed = session.execute(
            update(Document)
            .where(Document.id == document_id, Document.status == "queued")
            .values(status="processing", attempts=Document.attempts + 1)
        )
        session.commit()
        if claimed.rowcount:
            return session.get(Document, document_id, populate_existing=True)


def process(session: Session, document: Document, extractor=None) -> None:
    """Reads one claimed document. A failure goes back in the queue until attempts run out."""
    document_id = document.id
    try:
        pages = [
            Image.open(BytesIO(storage.page_image(session, document, n))).convert("RGB")
            for n in range(1, document.pages + 1)
        ]
        with storage.original_path(session, document) as path:
            reading = read_file(path, pages)
            result = (extractor or get_extractor()).extract(path, reading)
        business = session.get(Business, document.business_id)
        apply_extraction(document, result.document, reading.qr_url)
        document.text = reading.text
        document.extractor = result.extractor
        document.extracted = result.document.model_dump()
        document.cost_micro_usd += int(result.cost_usd * 1_000_000)
        document.supplier_name = usual_name(session, document)
        document.category = document.category or usual_category(session, document)
        document.error = None
        document.status = "needs_review"
        refresh(document, business)
        record(session, document.business_id, "System", "Read", document.id)
        session.commit()
    except Exception as error:
        log.exception("Could not process document %s", document_id)
        session.rollback()
        document = session.get(Document, document_id, populate_existing=True)
        if document is None:
            return
        failed = document.attempts >= get_settings().max_attempts
        document.status = "failed" if failed else "queued"
        document.error = str(error)[:500] or type(error).__name__
        if failed:
            record(session, document.business_id, "System", "Could not be read", document.id)
        session.commit()


def usual_name(session: Session, document: Document) -> str | None:
    """The spelling last approved for this PIN, when only capitals or spaces differ.

    Without this, "PWANI PAINTS LTD" on a scan would count as a second supplier.
    """
    if not (document.supplier_pin and document.supplier_name):
        return document.supplier_name
    known = session.scalar(
        select(Document.supplier_name)
        .where(
            Document.business_id == document.business_id,
            Document.status.in_(FINAL),
            Document.supplier_pin == document.supplier_pin,
        )
        .order_by(Document.approved_at.desc())
        .limit(1)
    )
    return (
        known if known and plain(known) == plain(document.supplier_name) else document.supplier_name
    )


def usual_category(session: Session, document: Document) -> str | None:
    """The category last approved for this supplier."""
    if document.supplier_pin:
        same = Document.supplier_pin == document.supplier_pin
    elif document.supplier_name:
        same = Document.supplier_name == document.supplier_name
    else:
        return None
    return session.scalar(
        select(Document.category)
        .where(
            Document.business_id == document.business_id,
            Document.status.in_(FINAL),
            Document.category.is_not(None),
            same,
        )
        .order_by(Document.approved_at.desc())
        .limit(1)
    )


# Access


def get_document(session: Session, member: Member, document_id: str) -> Document:
    """The document, if this person may see it. Anything else looks like it doesn't exist."""
    document = session.get(Document, document_id)
    if (
        document is None
        or document.business_id != member.business.id
        or not (member.can("view_all") or document.uploaded_by == member.user.id)
    ):
        raise HTTPException(404, "Document not found.")
    return document


# Correction


def _need(document: Document, *statuses: str) -> None:
    if document.status not in statuses:
        if document.status in FINAL:
            raise HTTPException(409, "This document is approved. Reopen it to make changes.")
        raise HTTPException(409, "This document isn't ready for that yet.")


def correct(session: Session, member: Member, document: Document, changes: dict) -> None:
    """Applies corrections and records each one with its old and new value."""
    _need(document, "needs_review")
    updates, lines, problems = _read_changes(session, member, document, changes)
    if problems:
        raise HTTPException(422, problems)
    _settle_original(document, updates)

    def note(name: str, old: str | None, new: str | None) -> None:
        business, who = member.business.id, member.user.name
        record(session, business, who, "Corrected", document.id, LABELS[name], old, new)

    for name, value in updates.items():
        old = getattr(document, name)
        if old != value:
            setattr(document, name, value)
            note(name, _show(session, name, old), _show(session, name, value))
    if lines is not None:
        before, after = describe_lines(document.lines), describe_lines(lines)
        if before != after:
            document.lines = lines
            note("line_items", before, after)
    refresh(document, member.business)
    session.commit()


def _read_changes(
    session: Session, member: Member, document: Document, changes: dict
) -> tuple[dict[str, object], list[LineItem] | None, dict[str, str]]:
    """The new values, the new lines if they were sent, and what is wrong with any of them."""
    updates: dict[str, object] = {}
    problems: dict[str, str] = {}
    for name, value in changes.items():
        if name == "line_items":
            continue
        if name == "original_id" and value:
            _check_original(session, member, document, value)
        updates[name], problem = _read_field(member.business, name, value)
        if problem:
            problems[name] = problem
    lines = None
    if "line_items" in changes:
        lines, problem = _read_lines(changes["line_items"] or [])
        if problem:
            problems["line_items"] = problem
    return updates, lines, problems


def _read_field(business: Business, name: str, value) -> tuple[object, str | None]:
    """One corrected value as it will be stored, and what is wrong with it, if anything."""
    blank = value is None or value == ""
    if name in TEXT_FIELDS:
        return clean_text(name, value), None
    if name in MONEY_FIELDS:
        cents = None if blank else to_cents(value)
        wrong = not blank and (cents is None or cents < 0)
        return cents, "Enter an amount, such as 1,250.00." if wrong else None
    if name in DATE_FIELDS:
        day = None if blank else to_date(value)
        wrong = not blank and day is None
        return day, "Enter a date, such as 2026-12-28." if wrong else None
    if name == "doc_type":
        return value, None if value in DOC_TYPES else "Choose a document type."
    if name == "original_id":
        return value or None, None
    if name == "original_not_held":
        return bool(value), None
    choices = {
        "category": (business.categories, "Choose a category from the list."),
        "exclusion_reason": (EXCLUSIONS, "Choose a reason from the list."),
    }
    if name not in choices:
        return None, "This field can't be changed."
    allowed, problem = choices[name]
    return value or None, problem if value and value not in allowed else None


def _settle_original(document: Document, updates: dict) -> None:
    """A credit note has a linked invoice or says it isn't held, never both. Others have neither."""
    if updates.get("original_id"):
        updates["original_not_held"] = False
    elif updates.get("original_not_held"):
        updates["original_id"] = None
    if updates.get("doc_type", document.doc_type) != "credit_note":
        updates |= {"original_id": None, "original_not_held": False}


def _check_original(session, member, document, original_id: str) -> None:
    original = session.get(Document, original_id)
    if (
        original is None
        or original.business_id != member.business.id
        or original.doc_type not in ("invoice", "receipt")
        or original.id == document.id
    ):
        raise HTTPException(422, {"original_id": "Choose an invoice from the list."})


def _read_lines(rows: list) -> tuple[list[LineItem], str | None]:
    lines = []
    for row in rows[:300]:
        if not any(row.get(k) for k in ("description", "quantity", "unit_price", "amount")):
            continue
        line = LineItem(
            position=len(lines),
            description=" ".join(str(row.get("description") or "").split())[:300] or None,
            quantity=to_thousandths(row.get("quantity")),
            unit_price=to_cents(row.get("unit_price")),
            amount=to_cents(row.get("amount")),
            vat_kind=row.get("vat_kind") or None,
        )
        for name in ("quantity", "unit_price", "amount"):
            number = getattr(line, name)
            if (row.get(name) and number is None) or (number or 0) < 0:
                return [], f"Line {len(lines) + 1}: enter a number for {name.replace('_', ' ')}."
        if line.vat_kind and line.vat_kind not in VAT_KINDS:
            return [], f"Line {len(lines) + 1}: choose a VAT rate from the list."
        lines.append(line)
    return lines, None


def describe_lines(lines: list[LineItem]) -> str:
    return "\n".join(
        f"{line.description or '(no description)'}, {format_quantity(line.quantity) or '?'} x "
        f"{format_cents(line.unit_price) or '?'} = {format_cents(line.amount) or '?'}"
        + (f", {VAT_KINDS[line.vat_kind]}" if line.vat_kind else "")
        for line in lines
    )


def _show(session: Session, name: str, value) -> str | None:
    if value is None or value is False:
        return None
    if name in MONEY_FIELDS:
        return format_cents(value)
    if name == "doc_type":
        return DOC_TYPES[value]
    if name == "original_id":
        original = session.get(Document, value)
        return original.number or original.filename if original else None
    return "Yes" if value is True else str(value)


# Decisions


def approve(
    session: Session, member: Member, document: Document, accept_warnings: bool, seconds: int | None
) -> None:
    _need(document, "needs_review")
    if member.business.separate_approver and document.uploaded_by == member.user.id:
        raise HTTPException(403, "Someone other than the person who uploaded this must approve it.")
    checks = run_checks(session, document, member.business)
    blocking = [c.message for c in checks if c.blocks]
    if blocking:
        raise HTTPException(409, "Before approving: " + " ".join(blocking))
    if checks and not accept_warnings:
        raise HTTPException(409, "This document has warnings. Look at them, then approve again.")
    # Only one of two people approving at the same moment succeeds.
    changed = session.execute(
        update(Document)
        .where(Document.id == document.id, Document.status == "needs_review")
        .values(
            status="approved",
            approved_by=member.user.id,
            approved_at=now(),
            review_seconds=min(seconds, 3600) if seconds and seconds > 0 else None,
        )
    )
    if not changed.rowcount:
        session.rollback()
        raise HTTPException(409, "Someone else has just approved this document.")
    accepted = "\n".join(c.message for c in checks) or None
    record(
        session,
        member.business.id,
        member.user.name,
        "Approved",
        document.id,
        "Warnings accepted" if accepted else None,
        None,
        accepted,
    )
    session.commit()
    session.refresh(document)


def reopen(session: Session, member: Member, document: Document) -> None:
    if document.status not in FINAL:
        raise HTTPException(409, "Only an approved document can be reopened.")
    was_exported = document.status == "exported"
    document.status = "needs_review"
    document.approved_by = document.approved_at = document.review_seconds = None
    record(
        session,
        member.business.id,
        member.user.name,
        "Reopened",
        document.id,
        None,
        "Already exported" if was_exported else None,
    )
    session.commit()


def retry(session: Session, member: Member, document: Document) -> None:
    _need(document, "failed")
    document.status, document.attempts, document.error = "queued", 0, None
    record(session, member.business.id, member.user.name, "Tried again", document.id)
    session.commit()


KRA_RESULTS = {
    "valid": "KRA shows it as valid",
    "not_found": "KRA has no record of it",
    "different": "KRA shows different details",
}


def record_kra_check(session: Session, member: Member, document: Document, result: str) -> None:
    """Notes what a person saw on KRA's own page. This system never decides it."""
    if document.status in ("queued", "processing", "failed"):
        raise HTTPException(409, "This document isn't ready for that yet.")
    if result not in KRA_RESULTS:
        raise HTTPException(422, "Choose what KRA showed.")
    old = KRA_RESULTS.get(document.kra_result)
    document.kra_result = result
    document.kra_checked_by, document.kra_checked_at = member.user.name, now()
    record(
        session,
        member.business.id,
        member.user.name,
        "Checked with KRA",
        document.id,
        None,
        old,
        KRA_RESULTS[result],
    )
    session.commit()


def delete(session: Session, member: Member, document: Document) -> None:
    if document.status == "processing":
        raise HTTPException(409, "Wait until this document has been read, then delete it.")
    for credit in session.scalars(select(Document).where(Document.original_id == document.id)):
        credit.original_id, credit.original_not_held = None, True
        record(session, member.business.id, member.user.name, "Original invoice deleted", credit.id)
    summary = json.dumps(
        {
            "file": document.filename,
            "supplier": document.supplier_name,
            "number": document.number,
            "total": format_cents(document.total),
        }
    )
    record(session, member.business.id, member.user.name, "Deleted", document.id, None, summary)
    session.delete(document)
    session.commit()
    storage.remove(document)


def suggested_original(session: Session, document: Document) -> Document | None:
    if document.original_id:
        return session.get(Document, document.original_id)
    return None if document.original_not_held else find_original(session, document)
