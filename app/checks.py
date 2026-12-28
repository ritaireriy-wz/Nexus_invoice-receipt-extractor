"""Turns extracted text into typed fields, then checks them.

Checks never change a value. They explain what a person should look at before approving.
"""

import re
from dataclasses import asdict, dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.extraction.base import ExtractedDocument
from app.models import Business, Document, LineItem
from app.money import format_cents, to_cents, to_date, to_thousandths
from app.tax import VAT_KINDS, is_kra_link, valid_pin, vat_percent

DOC_TYPES = {
    "invoice": "Invoice",
    "receipt": "Receipt",
    "credit_note": "Credit note",
    "other": "Other",
}
FINAL = ("approved", "exported")
EXCLUSIONS = [
    "Import of goods or services",
    "Interest",
    "Bank or mobile money fees",
    "Salaries and wages",
    "Airline ticket",
    "Other excluded expense",
]
TEXT_FIELDS = (
    "supplier_name",
    "supplier_pin",
    "buyer_pin",
    "number",
    "currency",
    "etims_number",
    "etims_time",
    "payment_method",
    "mpesa_code",
    "original_number",
    "credit_reason",
)
MONEY_FIELDS = ("subtotal", "discount", "vat", "total")
DATE_FIELDS = ("issue_date", "due_date")
LABELS = {
    "doc_type": "Document type",
    "supplier_name": "Supplier",
    "supplier_pin": "Supplier KRA PIN",
    "buyer_pin": "Your KRA PIN on the document",
    "number": "Document number",
    "issue_date": "Issue date",
    "due_date": "Due date",
    "currency": "Currency",
    "subtotal": "Subtotal",
    "discount": "Discount",
    "vat": "VAT",
    "total": "Total",
    "etims_number": "KRA invoice number",
    "etims_time": "KRA date and time",
    "qr_url": "KRA QR link",
    "payment_method": "Payment method",
    "mpesa_code": "M-Pesa code",
    "category": "Expense category",
    "original_number": "Original invoice number",
    "credit_reason": "Reason for credit",
    "original_id": "Linked invoice",
    "original_not_held": "Original invoice not in the system",
    "exclusion_reason": "Excluded from eTIMS",
    "line_items": "Line items",
}


@dataclass
class Check:
    field: str
    message: str
    blocks: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def clean_text(name: str, value) -> str | None:
    text = " ".join(str(value or "").split())
    if name in ("supplier_pin", "buyer_pin", "currency", "mpesa_code"):
        text = text.upper().replace(" ", "")
    limit = Document.__table__.c[name].type.length
    return text[:limit] or None


def apply_extraction(document: Document, extracted: ExtractedDocument, qr_url: str | None) -> None:
    document.doc_type = extracted.doc_type
    for name in TEXT_FIELDS:
        setattr(document, name, clean_text(name, getattr(extracted, name)))
    for name in MONEY_FIELDS:
        cents = to_cents(getattr(extracted, name))
        # Credit notes are often printed with minus signs. Store sizes, subtract in the sums.
        setattr(document, name, None if cents is None else abs(cents))
    for name in DATE_FIELDS:
        setattr(document, name, to_date(getattr(extracted, name)))
    document.qr_url = qr_url
    document.lines = [
        LineItem(
            position=position,
            description=(line.description or "")[:300] or None,
            quantity=_size(to_thousandths(line.quantity)),
            unit_price=_size(to_cents(line.unit_price)),
            amount=_size(to_cents(line.amount)),
            vat_kind=line.vat_kind,
        )
        for position, line in enumerate(extracted.line_items[:300])
    ]


def _size(number: int | None) -> int | None:
    return None if number is None else abs(number)


def refresh(document: Document, business: Business) -> None:
    """Updates the values that depend on others. Call after any change to a document."""
    document.issue_month = document.issue_date.strftime("%Y-%m") if document.issue_date else None
    if document.exclusion_reason:
        document.evidence = "excluded"
    elif document.doc_type in (None, "other"):
        document.evidence = "not_checked"
    else:
        document.evidence = "missing" if missing_evidence(document, business) else "complete"


def evidence_parts(document: Document, business: Business) -> list[dict]:
    """The four eTIMS details a claim rests on, and whether each one is there."""
    buyer_ok = valid_pin(document.buyer_pin) and document.buyer_pin == business.kra_pin
    return [
        {"name": "Supplier PIN", "ok": valid_pin(document.supplier_pin)},
        {"name": "Your PIN", "ok": bool(buyer_ok)},
        {"name": "KRA invoice number", "ok": bool(document.etims_number)},
        {"name": "KRA QR link", "ok": is_kra_link(document.qr_url)},
    ]


def missing_evidence(document: Document, business: Business) -> list[str]:
    missing = [part["name"] for part in evidence_parts(document, business) if not part["ok"]]
    if document.vat is None:
        missing.append("VAT amount")
    if document.issue_date is None:
        missing.append("Date")
    return missing


def run_checks(session: Session, document: Document, business: Business) -> list[Check]:
    checks: list[Check] = []

    def add(field: str, message: str, blocks: bool = False) -> None:
        checks.append(Check(field, message, blocks))

    if document.doc_type in (None, "other"):
        add(
            "doc_type",
            "Choose invoice, receipt or credit note. Other documents can't be approved.",
            True,
        )
    for name in ("supplier_name", "issue_date", "currency", "total"):
        if getattr(document, name) is None:
            add(name, f"{LABELS[name]} is blank. Fill it in from the document.", True)
    if document.currency and not re.fullmatch("[A-Z]{3}", document.currency):
        add("currency", "Use a three-letter code, such as KES.", True)
    elif document.currency and document.currency != "KES":
        add("currency", f"This document is in {document.currency}, not Kenyan shillings.")
    for name in ("number", "subtotal", "vat"):
        if getattr(document, name) is None:
            add(name, f"{LABELS[name]} is blank.")

    _check_dates(document, add)
    _check_amounts(document, add)
    if document.doc_type != "other" and not document.exclusion_reason:
        _check_etims(document, business, add)
    _check_duplicates(session, document, add)
    if document.doc_type == "credit_note":
        _check_credit(session, document, add)
    _check_against_text(document, add)
    return checks


def _check_dates(document: Document, add) -> None:
    from app.config import NAIROBI
    from app.models import now

    today = now().astimezone(NAIROBI).date()
    if document.issue_date and document.issue_date > today:
        add("issue_date", "The issue date is in the future.")
    if document.issue_date and document.due_date and document.due_date < document.issue_date:
        add("due_date", "The due date is before the issue date.")


def _check_amounts(document: Document, add) -> None:
    allowance = int(get_settings().rounding_allowance * 100)
    if None not in (document.subtotal, document.vat, document.total):
        expected = document.subtotal - (document.discount or 0) + document.vat
        if abs(expected - document.total) > allowance:
            add(
                "total",
                f"Subtotal, discount and VAT come to {format_cents(expected)}, not {format_cents(document.total)}.",
            )
    for line in document.lines:
        if None in (line.quantity, line.unit_price, line.amount):
            continue
        expected = round(line.quantity * line.unit_price / 1000)
        if abs(expected - line.amount) > allowance:
            add(
                "line_items",
                f"Line {line.position + 1}: quantity times price is {format_cents(expected)}, not {format_cents(line.amount)}.",
            )
    amounts = [line.amount for line in document.lines]
    if amounts and None not in amounts:
        # Line prices may be shown before VAT (most invoices) or with it (most tills).
        targets = [t for t in (document.subtotal, document.total) if t is not None]
        if document.total is not None and document.discount:
            targets.append(document.total + document.discount)
        if targets and all(abs(sum(amounts) - t) > allowance for t in targets):
            add(
                "line_items",
                f"The lines add up to {format_cents(sum(amounts))}, which matches neither the subtotal nor the total.",
            )
        _check_vat(document, add, allowance)


def _check_vat(document: Document, add, allowance: int) -> None:
    if document.vat is None or document.issue_date is None or document.discount:
        return
    if any(line.vat_kind is None for line in document.lines):
        return
    before = included = 0.0
    for line in document.lines:
        percent = vat_percent(line.vat_kind, document.issue_date)
        if percent is None:
            add(
                "line_items",
                f"Line {line.position + 1}: the {VAT_KINDS[line.vat_kind].lower()} did not apply on this date.",
            )
            return
        rate = float(percent)
        before += line.amount * rate / 100
        included += line.amount * rate / (100 + rate)
    if min(abs(before - document.vat), abs(included - document.vat)) > allowance:
        add(
            "vat",
            f"At the rates on the lines, VAT should be {format_cents(round(before))}, or {format_cents(round(included))} if prices include it.",
        )


def _check_etims(document: Document, business: Business, add) -> None:
    if not document.supplier_pin:
        add("supplier_pin", "The supplier's KRA PIN is missing.")
    elif not valid_pin(document.supplier_pin):
        add("supplier_pin", "A KRA PIN has one letter, nine digits and one letter.")
    if not document.buyer_pin:
        add("buyer_pin", "Your KRA PIN is missing. Ask the supplier to correct it.")
    elif not valid_pin(document.buyer_pin):
        add("buyer_pin", "A KRA PIN has one letter, nine digits and one letter.")
    elif not business.kra_pin:
        add("buyer_pin", "Add your business PIN in Settings so it can be compared.")
    elif document.buyer_pin != business.kra_pin:
        add("buyer_pin", f"This is not your business PIN ({business.kra_pin}).")
    if not document.etims_number:
        add("etims_number", "No KRA control unit invoice number was found.")
    if not document.qr_url:
        add("qr_url", "No KRA QR code was found.")
    elif not is_kra_link(document.qr_url):
        add("qr_url", "The QR code does not lead to KRA's website. Do not open it.")


def _check_duplicates(session: Session, document: Document, add) -> None:
    others = select(Document).where(
        Document.business_id == document.business_id, Document.id != document.id
    )
    same_file = session.scalars(others.where(Document.sha256 == document.sha256)).first()
    if same_file:
        add("number", f"Possible duplicate: the same file was uploaded as {same_file.filename}.")
        return
    if not (document.number and (document.supplier_pin or document.supplier_name)):
        return
    # Match on the PIN when both have one, because the supplier's name can be spelled two ways.
    for other in session.scalars(
        others.where(
            func.lower(Document.number) == document.number.lower(),
            Document.doc_type == document.doc_type,
        )
    ):
        if document.supplier_pin and other.supplier_pin:
            same = document.supplier_pin == other.supplier_pin
        else:
            same = plain(document.supplier_name) == plain(other.supplier_name)
        if same:
            add(
                "number",
                f"Possible duplicate: {document.number} from this supplier is already recorded in {other.filename}.",
            )
            return


def plain(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def find_original(session: Session, document: Document) -> Document | None:
    """The invoice a credit note seems to refer to. A person still confirms it."""
    if document.doc_type != "credit_note" or not document.original_number:
        return None
    for invoice in session.scalars(
        select(Document).where(
            Document.business_id == document.business_id,
            Document.doc_type.in_(("invoice", "receipt")),
            func.lower(Document.number) == document.original_number.lower(),
        )
    ):
        if document.supplier_pin and invoice.supplier_pin:
            if document.supplier_pin == invoice.supplier_pin:
                return invoice
        elif plain(document.supplier_name) == plain(invoice.supplier_name):
            return invoice
    return None


def _check_credit(session: Session, document: Document, add) -> None:
    if not document.original_number:
        add(
            "original_number",
            "The original invoice number is missing. eTIMS credit notes must refer to the invoice they correct.",
        )
    if not document.original_id and not document.original_not_held:
        add(
            "original_id",
            "Confirm which invoice this credits, or say it isn't in the system.",
            True,
        )
        return
    original = session.get(Document, document.original_id) if document.original_id else None
    if original and original.total is not None and document.total is not None:
        if original.currency != document.currency:
            add("currency", f"The original invoice is in {original.currency}.")
            return
        # Count every credit note already linked to this invoice, not just this one.
        already = session.scalar(
            select(func.coalesce(func.sum(Document.total), 0)).where(
                Document.business_id == document.business_id,
                Document.original_id == original.id,
                Document.doc_type == "credit_note",
                Document.id != document.id,
            )
        )
        if already + document.total > original.total:
            add(
                "total",
                f"Credits against {original.number} would come to {format_cents(already + document.total)}, more than its total of {format_cents(original.total)}.",
            )


def _check_against_text(document: Document, add) -> None:
    """Looks for what the extractor returned in the document's own text.

    This catches a believable value that isn't on the page. Values a person typed are skipped.
    """
    if not document.text or not document.extracted:
        return
    text = re.sub(r"[\s,]", "", document.text).lower()
    for name in ("number", "supplier_pin", "etims_number", *MONEY_FIELDS):
        value, read = getattr(document, name), document.extracted.get(name)
        if value is None or read is None:
            continue
        if name in MONEY_FIELDS:
            if value != _size(to_cents(read)):
                continue
            whole = value // 100
            found = f"{whole}.{value % 100:02d}" in text or (
                value % 100 == 0 and str(whole) in text
            )
            # VAT printed as one row per rate is added up, so the sum itself isn't on the page.
            if name == "vat" and document.extractor == "local":
                continue
        else:
            if value != clean_text(name, read):
                continue
            found = re.sub(r"\s", "", value).lower().replace("\\", "/") in text.replace("\\", "/")
        if not found:
            add(
                name,
                f"{LABELS[name]} could not be matched to the text on the page. Compare it with the original.",
            )
