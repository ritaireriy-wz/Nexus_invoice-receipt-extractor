"""Figures for the dashboard and rows for the exports.

Both start from approved_filters(), so the dashboard and the spreadsheet always agree.
Credit notes count as negative amounts in the month they were issued.
"""

import csv
import io
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, selectinload

from app.checks import DOC_TYPES, FINAL, missing_evidence, run_checks
from app.config import NAIROBI, get_settings
from app.models import Business, Document, ManualTiming, now
from app.money import from_cents
from app.tax import VAT_KINDS, next_vat_date, vat_percent

EVIDENCE = {
    "complete": "Details complete",
    "missing": "Details missing",
    "excluded": "Excluded from eTIMS",
    "not_checked": "Not checked",
}


@dataclass
class Period:
    first: str  # "2026-07"
    last: str
    supplier: str | None = None
    category: str | None = None


def today() -> date:
    return now().astimezone(NAIROBI).date()


def month_back(day: date, months: int) -> str:
    index = day.year * 12 + day.month - 1 - months
    return f"{index // 12}-{index % 12 + 1:02d}"


def make_period(first=None, last=None, supplier=None, category=None) -> Period:
    """Defaults to the last six months, including this one."""
    last = last or month_back(today(), 0)
    first = first or month_back(date.fromisoformat(f"{last}-01"), 5)
    if first > last:
        first, last = last, first
    return Period(first, last, supplier or None, category or None)


def approved_filters(business_id: str, period: Period) -> list:
    filters = [
        Document.business_id == business_id,
        Document.status.in_(FINAL),
        Document.issue_month >= period.first,
        Document.issue_month <= period.last,
    ]
    if period.supplier:
        filters.append(Document.supplier_name == period.supplier)
    if period.category:
        filters.append(Document.category == period.category)
    return filters


SIGN = case((Document.doc_type == "credit_note", -1), else_=1)
NET_TOTAL = func.coalesce(func.sum(SIGN * Document.total), 0)
NET_VAT = func.coalesce(func.sum(SIGN * func.coalesce(Document.vat, 0)), 0)


def dashboard(session: Session, business: Business, period: Period) -> dict:
    filters = approved_filters(business.id, period)
    shillings = [*filters, Document.currency == "KES"]
    purchases, vat, count = session.execute(
        select(NET_TOTAL, NET_VAT, func.count()).where(*shillings)
    ).one()

    credits = session.scalar(
        select(func.coalesce(func.sum(Document.total), 0)).where(
            *shillings, Document.doc_type == "credit_note"
        )
    )

    def grouped(column):
        return session.execute(
            select(column, NET_TOTAL).where(*shillings).group_by(column).order_by(NET_TOTAL.desc())
        ).all()

    by_month = dict(grouped(Document.issue_month))
    months, month = [], period.first
    while month <= period.last and len(months) < 60:
        months.append(month)
        month = month_back(date.fromisoformat(f"{month}-01"), -1)

    # Only purchases can support a claim, so credit notes are left out of the tax gaps.
    gaps = session.execute(
        select(
            Document.supplier_name,
            func.sum(Document.total),
            func.sum(func.coalesce(Document.vat, 0)),
            func.count(),
        )
        .where(*shillings, Document.evidence == "missing", Document.doc_type != "credit_note")
        .group_by(Document.supplier_name)
        .order_by(func.sum(Document.total).desc())
    ).all()
    other = session.execute(
        select(Document.currency, NET_TOTAL, func.count())
        .where(*filters, Document.currency != "KES")
        .group_by(Document.currency)
    ).all()

    return {
        "period": {"first": period.first, "last": period.last},
        "bought": from_cents(purchases + credits),
        "credits": from_cents(credits),
        "purchases": from_cents(purchases),
        "vat": from_cents(vat),
        "documents": count,
        "missing": {
            "total": from_cents(sum(g[1] for g in gaps)),
            "vat": from_cents(sum(g[2] for g in gaps)),
            "documents": sum(g[3] for g in gaps),
            "suppliers": [
                {
                    "supplier": g[0],
                    "total": from_cents(g[1]),
                    "vat": from_cents(g[2]),
                    "documents": g[3],
                }
                for g in gaps
            ],
        },
        "by_month": [{"name": m, "total": from_cents(by_month.get(m, 0))} for m in months],
        "by_supplier": _top(grouped(Document.supplier_name), 8, "Other suppliers"),
        "by_category": _top(grouped(Document.category), 10, "Other categories"),
        "other_currencies": [
            {"currency": c, "total": from_cents(t), "documents": n} for c, t, n in other
        ],
        "queue": queue_figures(session, business),
        "time_saved": time_saved(session, business.id, filters),
    }


def _top(rows, limit: int, rest_name: str) -> list[dict]:
    items = [{"name": name or "No category", "total": from_cents(total)} for name, total in rows]
    if len(items) <= limit:
        return items
    rest = sum(item["total"] for item in items[limit:])
    return [*items[:limit], {"name": rest_name, "total": rest}]


def queue_figures(session: Session, business: Business) -> dict:
    waiting = session.scalars(
        select(Document).where(
            Document.business_id == business.id, Document.status == "needs_review"
        )
    ).all()
    duplicates = [
        d.id
        for d in waiting
        if any("duplicate" in c.message for c in run_checks(session, d, business))
    ]
    states = dict(
        session.execute(
            select(Document.status, func.count())
            .where(Document.business_id == business.id)
            .group_by(Document.status)
        ).all()
    )
    due = next_vat_date(today(), get_settings().vat_due_day)
    return {
        "waiting": len(waiting),
        "duplicates": len(duplicates),
        "reading": states.get("queued", 0) + states.get("processing", 0),
        "failed": states.get("failed", 0),
        "next_vat_date": due,
        "days_to_vat": (due - today()).days,
    }


def time_saved(session: Session, business_id: str, filters: list) -> dict:
    """An estimate against the business's own timings, never against an assumed figure."""
    needed = get_settings().timings_needed
    by_hand = session.scalars(
        select(ManualTiming.seconds).where(ManualTiming.business_id == business_id)
    ).all()
    reviews = session.scalars(
        select(Document.review_seconds).where(*filters, Document.review_seconds.is_not(None))
    ).all()
    result = {"timed": len(by_hand), "needed": needed, "hours": None}
    if len(by_hand) >= needed and reviews:
        saved = statistics.median(by_hand) - statistics.median(reviews)
        result["hours"] = round(max(saved, 0) * len(reviews) / 3600, 1)
        result["by_hand"] = round(statistics.median(by_hand))
        result["with_review"] = round(statistics.median(reviews))
        result["documents"] = len(reviews)
    return result


def filter_choices(session: Session, business_id: str) -> tuple[list[str], list[str]]:
    """Suppliers and categories that appear on approved documents."""
    base = select(Document).where(Document.business_id == business_id, Document.status.in_(FINAL))

    def names(column):
        query = base.with_only_columns(column).where(column.is_not(None)).distinct()
        return list(session.scalars(query.order_by(column)))

    return names(Document.supplier_name), names(Document.category)


def suppliers_to_chase(session: Session, business: Business) -> list[dict]:
    """Every purchase with missing eTIMS details, approved or not, grouped by supplier."""
    groups: dict[str, dict] = {}
    for document in session.scalars(
        select(Document)
        .where(
            Document.business_id == business.id,
            Document.evidence == "missing",
            Document.status.in_(("needs_review", *FINAL)),
        )
        .order_by(Document.issue_date.desc())
    ):
        name = document.supplier_name or "Supplier not known"
        group = groups.setdefault(
            name, {"supplier": name, "totals": defaultdict(int), "documents": []}
        )
        sign = -1 if document.doc_type == "credit_note" else 1
        if sign > 0:
            group["totals"][document.currency or "KES"] += document.total or 0
        group["documents"].append(
            {"document": document, "missing": missing_evidence(document, business)}
        )
    return sorted(groups.values(), key=lambda g: -g["totals"]["KES"])


# Exports

DOCUMENT_COLUMNS = [
    "Document type",
    "Supplier",
    "Supplier PIN",
    "Number",
    "Issue date",
    "Due date",
    "Currency",
    "Before discount and VAT",
    "Discount",
    "VAT",
    "Total",
    "Category",
    "Payment method",
    "M-Pesa code",
    "KRA invoice number",
    "Buyer PIN",
    "eTIMS details",
    "Excluded because",
    "KRA check",
    "Original invoice",
    "Credit reason",
    "File",
    "Reference",
]
LINE_COLUMNS = [
    "Reference",
    "Document type",
    "Supplier",
    "Number",
    "Issue date",
    "Currency",
    "Description",
    "Quantity",
    "Unit price",
    "Amount",
    "VAT rate",
]
VAT_COLUMNS = [
    "Month",
    "Supplier PIN",
    "Supplier",
    "Document type",
    "Number",
    "KRA invoice number",
    "Issue date",
    "Taxable amount",
    "Amount before VAT",
    "VAT",
    "Total",
    "eTIMS details",
    "Original invoice",
]


def export_documents(session: Session, business_id: str, period: Period) -> list[Document]:
    return list(
        session.scalars(
            select(Document)
            .where(*approved_filters(business_id, period))
            .options(selectinload(Document.lines))
            .order_by(Document.issue_date, Document.supplier_name, Document.number)
        )
    )


def _signed(document: Document, cents: int | None):
    if cents is None:
        return None
    return from_cents(-cents if document.doc_type == "credit_note" else cents)


def document_row(d: Document) -> list:
    from app.documents import KRA_RESULTS

    return [
        DOC_TYPES[d.doc_type],
        d.supplier_name,
        d.supplier_pin,
        d.number,
        d.issue_date,
        d.due_date,
        d.currency,
        _signed(d, d.subtotal),
        _signed(d, d.discount),
        _signed(d, d.vat),
        _signed(d, d.total),
        d.category,
        d.payment_method,
        d.mpesa_code,
        d.etims_number,
        d.buyer_pin,
        EVIDENCE[d.evidence],
        d.exclusion_reason,
        KRA_RESULTS.get(d.kra_result),
        d.original_number,
        d.credit_reason,
        d.filename,
        d.id,
    ]


def line_rows(d: Document) -> list[list]:
    rows = []
    for line in d.lines:
        percent = vat_percent(line.vat_kind, d.issue_date) if line.vat_kind else None
        rate = VAT_KINDS.get(line.vat_kind)
        if percent:
            rate = f"{percent}%"
        quantity = None if line.quantity is None else line.quantity / 1000
        rows.append(
            [
                d.id,
                DOC_TYPES[d.doc_type],
                d.supplier_name,
                d.number,
                d.issue_date,
                d.currency,
                line.description,
                quantity,
                from_cents(line.unit_price),
                _signed(d, line.amount),
                rate,
            ]
        )
    return rows


def vat_row(d: Document) -> list:
    before = None if d.total is None else d.total - (d.vat or 0)
    return [
        d.issue_month,
        d.supplier_pin,
        d.supplier_name,
        DOC_TYPES[d.doc_type],
        d.number,
        d.etims_number,
        d.issue_date,
        _signed(d, taxable_amount(d)),
        _signed(d, before),
        _signed(d, d.vat),
        _signed(d, d.total),
        EVIDENCE[d.evidence],
        d.original_number,
    ]


def taxable_amount(d: Document) -> int | None:
    """The part charged at 16% or 8%. Blank unless every line shows its rate."""
    if d.vat == 0:
        return 0
    if not d.lines or d.discount or d.subtotal is None:
        return None
    if any(line.vat_kind is None or line.amount is None for line in d.lines):
        return None
    if abs(sum(line.amount for line in d.lines) - d.subtotal) > 100:
        return None  # the lines include VAT, so they can't be added up as they are
    return sum(line.amount for line in d.lines if line.vat_kind in ("standard", "reduced"))


def to_excel(documents: list[Document]) -> bytes:
    book = Workbook()
    book.remove(book.active)
    shillings = [d for d in documents if d.currency == "KES"]
    _sheet(book, "Documents", DOCUMENT_COLUMNS, [document_row(d) for d in documents])
    _sheet(book, "Line items", LINE_COLUMNS, [r for d in documents for r in line_rows(d)])
    _sheet(book, "VAT purchases (KES)", VAT_COLUMNS, [vat_row(d) for d in shillings])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _sheet(book: Workbook, title: str, columns: list[str], rows: list[list]) -> None:
    sheet = book.create_sheet(title)
    sheet.append(columns)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="10312B")
    for r, row in enumerate(rows, 2):
        for c, value in enumerate(row, 1):
            cell = sheet.cell(r, c)
            if isinstance(value, str):
                # Always text, so "=..." from a document can never run as a formula.
                cell.value = _printable(value)
                cell.data_type = "s"
                cell.quotePrefix = value.startswith(("=", "+", "-", "@"))
            elif value is not None:
                cell.value = value
                if isinstance(value, date):
                    cell.number_format = "dd mmm yyyy"
                elif columns[c - 1] != "Quantity":
                    cell.number_format = "#,##0.00"
    for c, name in enumerate(columns, 1):
        longest = max([len(name), *(len(str(row[c - 1] or "")) for row in rows[:200])])
        sheet.column_dimensions[get_column_letter(c)].width = min(longest + 3, 42)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def _printable(text: str) -> str:
    return "".join(ch for ch in text if ch >= " " or ch in "\n\t")


def to_csv(documents: list[Document]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(DOCUMENT_COLUMNS)
    for document in documents:
        writer.writerow(
            f"'{v}" if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v
            for v in document_row(document)
        )
    # The mark at the start tells Excel that the file is UTF-8.
    return buffer.getvalue().encode("utf-8-sig")
