"""Draws made-up Kenyan invoices, till receipts and credit notes, with the right answers.

    python -m samples.generate --count 120 --out samples/generated

Every business, PIN, number and price here is invented. The PINs are mostly zeros so they can't
be mistaken for real ones, and each page says that it is a sample.
"""

import argparse
import io
import json
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
import qrcode
from PIL import Image, ImageFilter
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

BUYER = ("Baraka Hardware & Supplies", "P000000555B")
A4 = (210 * mm, 297 * mm)
NOTICE = "Sample document. All names, PINs and amounts are made up."

# name, PIN, layout, expense category, [(item, price before VAT, VAT kind)]
SUPPLIERS = [
    (
        "Mlima Cement Distributors",
        "P000000101A",
        "classic",
        "Stock for sale",
        [
            ("Portland cement 50kg bag", 690, "standard"),
            ("Binding wire 25kg roll", 3850, "standard"),
            ("Steel bar Y12 12m", 1240, "standard"),
            ("Roofing nails 1kg", 265, "standard"),
        ],
    ),
    (
        "Pwani Paints Ltd",
        "P000000102C",
        "modern",
        "Stock for sale",
        [
            ("Emulsion paint white 20L", 4200, "standard"),
            ("Gloss paint green 4L", 2150, "standard"),
            ("Paint roller 9 inch", 380, "standard"),
            ("Turpentine 5L", 975, "standard"),
        ],
    ),
    (
        "Savanna Office Mart",
        "P000000103E",
        "classic",
        "Office supplies",
        [
            ("A4 paper ream 80gsm", 560, "standard"),
            ("Toner cartridge black", 7400, "standard"),
            ("Box file lever arch", 210, "standard"),
            ("Receipt book duplicate", 145, "standard"),
        ],
    ),
    (
        "Umoja Transport Services",
        "P000000104G",
        "plain",
        "Transport",
        [
            ("Delivery Nairobi to Thika", 6500, "standard"),
            ("Delivery Nairobi to Nakuru", 14800, "standard"),
            ("Loading and offloading", 1800, "standard"),
        ],
    ),
    (
        "Jua Kali Fabricators",
        "P000000105J",
        "plain",
        "Repairs and maintenance",
        [
            ("Steel shelving unit", 11500, "standard"),
            ("Welding repair, gate hinge", 2400, "standard"),
            ("Padlock 60mm", 640, "standard"),
        ],
    ),
    (
        "Twiga Fuel Station",
        "P000000106L",
        "till",
        "Fuel",
        [
            ("Diesel per litre", Decimal("171.30"), "reduced"),
            ("Super petrol per litre", Decimal("178.90"), "reduced"),
        ],
    ),
    (
        "Soko Mini Supermarket",
        "P000000107N",
        "till",
        "Office supplies",
        [
            ("Maize flour 2kg", 165, "zero"),
            ("Cooking oil 1L", 310, "standard"),
            ("Tissue paper 10 pack", 420, "standard"),
            ("Drinking water 18.9L", 380, "standard"),
            ("Sugar 2kg", 295, "standard"),
        ],
    ),
    (
        "Kifaru Security Ltd",
        "P000000108Q",
        "modern",
        "Security",
        [
            ("Night guard service, one month", 28500, "standard"),
            ("Alarm response, one month", 6200, "standard"),
        ],
    ),
]
REASONS = ["Goods returned", "Price correction", "Damaged on delivery"]


@dataclass
class Sample:
    doc_type: str
    supplier_name: str
    supplier_pin: str
    layout: str
    category: str
    number: str
    issue_date: date
    lines: list
    buyer_pin: str | None = BUYER[1]
    due_date: date | None = None
    etims_number: str | None = None
    etims_time: str | None = None
    original_number: str | None = None
    credit_reason: str | None = None
    payment_method: str | None = None
    mpesa_code: str | None = None
    wrong_total: Decimal = Decimal(0)
    title: str = ""
    medium: str = "pdf"
    notes: list = field(default_factory=list)

    @property
    def subtotal(self) -> Decimal:
        return sum((line["amount"] for line in self.lines), Decimal(0))

    @property
    def vat(self) -> Decimal:
        return sum((line["vat"] for line in self.lines), Decimal(0))

    @property
    def total(self) -> Decimal:
        return self.subtotal + self.vat + self.wrong_total

    def answers(self) -> dict:
        return {
            "doc_type": self.doc_type,
            "supplier_name": self.supplier_name,
            "supplier_pin": self.supplier_pin,
            "buyer_pin": self.buyer_pin,
            "number": self.number,
            "issue_date": self.issue_date.isoformat(),
            "due_date": self.due_date.isoformat() if self.due_date else None,
            "currency": "KES",
            "subtotal": f"{self.subtotal:.2f}",
            "vat": f"{self.vat:.2f}",
            "total": f"{self.total:.2f}",
            "etims_number": self.etims_number,
            "original_number": self.original_number,
            "mpesa_code": self.mpesa_code,
            "line_count": len(self.lines),
        }


PERCENT = {"standard": 16, "reduced": 8, "zero": 0, "exempt": 0}


def _line(rng, item, quantity) -> dict:
    name, price, kind = item
    price = Decimal(price).quantize(Decimal("0.01"))
    amount = (price * quantity).quantize(Decimal("0.01"))
    vat = (amount * PERCENT[kind] / 100).quantize(Decimal("0.01"))
    return {
        "name": name,
        "quantity": quantity,
        "price": price,
        "amount": amount,
        "kind": kind,
        "vat": vat,
    }


def make_samples(count: int, end: date, days: int = 170, seed: int = 7) -> list[Sample]:
    """A mix that looks like a small shop's paperwork, including the usual problems."""
    rng = random.Random(seed)
    samples: list[Sample] = []
    for index in range(count):
        name, pin, layout, category, items = SUPPLIERS[index % len(SUPPLIERS)]
        issued = end - timedelta(days=round(days * (count - 1 - index) / max(count - 1, 1)))
        serial = 1200 + index * 7
        if layout == "till":
            chosen = rng.sample(items, k=1 if category == "Fuel" else rng.randint(2, 4))
        else:
            chosen = rng.sample(items, k=rng.randint(1, len(items)))
        lines = []
        for item in chosen:
            if category == "Fuel":
                quantity = Decimal(rng.randint(150, 620)) / 10
            elif item[1] > 5000:
                quantity = Decimal(rng.randint(1, 3))
            else:
                quantity = Decimal(rng.randint(1, 24))
            lines.append(_line(rng, item, quantity))
        sample = Sample(
            doc_type="receipt" if layout == "till" else "invoice",
            supplier_name=name,
            supplier_pin=pin,
            layout=layout,
            category=category,
            number={
                "classic": f"INV-{serial}",
                "modern": f"{issued:%y}/{serial}",
                "plain": f"{serial}",
                "till": f"R{serial:06d}",
            }[layout],
            issue_date=issued,
            lines=lines,
            etims_number=f"KRACU0400000{index % len(SUPPLIERS):03d}/{serial}",
            etims_time=f"{issued:%d/%m/%Y} {rng.randint(8, 17):02d}:{rng.randint(0, 59):02d}:12",
        )
        if layout in ("classic", "modern"):
            sample.due_date = issued + timedelta(days=30)
        if layout == "till":
            sample.payment_method = rng.choice(["M-Pesa", "Cash"])
            if sample.payment_method == "M-Pesa":
                sample.mpesa_code = "S" + "".join(rng.choices("ABCDEFGHJK23456789", k=8)) + "7"
        problem = index % 11
        if problem == 3 or (layout == "till" and problem in (5, 7)):
            sample.buyer_pin = None
        elif problem == 6:
            sample.etims_number = sample.etims_time = None
        elif problem == 8 and layout != "till":
            sample.buyer_pin = "P000000999Z"
        elif problem == 9 and layout != "till":
            sample.wrong_total = Decimal(900)
        if layout == "till":
            sample.medium = "photo"
        elif index % 5 == 2:
            sample.medium = "scan"
        invoices = [s for s in samples if s.doc_type == "invoice" and s.layout == layout]
        if index % 9 == 8 and invoices:
            original = invoices[-1]
            returned = original.lines[0]
            quantity = max(Decimal(1), returned["quantity"] // 4)
            item = (returned["name"], returned["price"], returned["kind"])
            sample.doc_type = "credit_note"
            sample.supplier_name, sample.supplier_pin = (
                original.supplier_name,
                original.supplier_pin,
            )
            sample.category = original.category
            sample.number = f"CN-{serial}"
            sample.lines = [_line(rng, item, quantity)]
            sample.original_number = original.number
            sample.credit_reason = rng.choice(REASONS)
            sample.due_date = None
            sample.wrong_total = Decimal(0)
        elif index % 29 == 27 and layout != "till":
            sample.doc_type = "other"
            sample.title = "PROFORMA INVOICE"
            sample.etims_number = sample.etims_time = None
        samples.append(sample)
    return samples


# Drawing


def money(value: Decimal) -> str:
    return f"{value:,.2f}"


def quantity_text(value: Decimal) -> str:
    return f"{value:f}".rstrip("0").rstrip(".") if "." in f"{value:f}" else f"{value:f}"


def _qr(sample: Sample) -> ImageReader:
    code = qrcode.QRCode(border=2, box_size=8)
    number = sample.etims_number.replace("/", "")
    code.add_data(
        "https://etims.kra.go.ke/common/link/etims/receipt/indexEtimsReceiptData"
        f"?Data=SAMPLE{sample.supplier_pin}{number}"
    )
    buffer = io.BytesIO()
    code.make_image().save(buffer, "PNG")
    buffer.seek(0)
    return ImageReader(buffer)


def _title(sample: Sample) -> str:
    if sample.title:
        return sample.title
    return {"invoice": "TAX INVOICE", "receipt": "CASH SALE", "credit_note": "CREDIT NOTE"}[
        sample.doc_type
    ]


class _Pen:
    """Small helper that measures from the top of the page, in millimetres."""

    def __init__(self, canvas: Canvas, height: float):
        self.canvas, self.height = canvas, height

    def text(self, x, y, value, size=10, bold=False, right=False, colour="#1b1b1b", font=None):
        self.canvas.setFont(font or ("Helvetica-Bold" if bold else "Helvetica"), size)
        self.canvas.setFillColor(HexColor(colour))
        draw = self.canvas.drawRightString if right else self.canvas.drawString
        draw(x * mm, self.height - y * mm, str(value))

    def rule(self, x0, x1, y, colour="#999999", dash=None):
        self.canvas.setStrokeColor(HexColor(colour))
        self.canvas.setDash(*(dash or ()))
        self.canvas.line(x0 * mm, self.height - y * mm, x1 * mm, self.height - y * mm)

    def box(self, x, y, width, height, colour):
        self.canvas.setFillColor(HexColor(colour))
        self.canvas.rect(x * mm, self.height - (y + height) * mm, width * mm, height * mm, 0, 1)


def draw_pdf(sample: Sample) -> bytes:
    buffer = io.BytesIO()
    if sample.layout == "till":
        size = (80 * mm, (112 + 9 * len(sample.lines) + (58 if sample.etims_number else 0)) * mm)
    else:
        size = A4
    # invariant keeps the files identical from one run to the next
    canvas = Canvas(buffer, pagesize=size, invariant=1)
    canvas.setTitle(f"Sample {sample.number}")
    pen = _Pen(canvas, size[1])
    {"classic": _classic, "modern": _modern, "plain": _plain, "till": _till}[sample.layout](
        pen, sample
    )
    canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def _control_unit(pen: _Pen, sample: Sample, x: float, y: float, qr_x: float, qr_y: float):
    if not sample.etims_number:
        return
    unit = sample.etims_number.split("/")[0]
    pen.text(x, y, "SCU INFORMATION", 8.5, bold=True)
    pen.text(x, y + 5, f"Date: {sample.etims_time}", 8.5)
    pen.text(x, y + 10, f"SCU ID: {unit}", 8.5)
    pen.text(x, y + 15, f"CU INVOICE NO: {sample.etims_number}", 8.5)
    pen.text(x, y + 20, "Receipt signature: SAMP-LE00-0000-0000", 8.5)
    pen.canvas.drawImage(_qr(sample), qr_x * mm, pen.height - (qr_y + 30) * mm, 30 * mm, 30 * mm)


def _classic(pen: _Pen, s: Sample):
    pen.text(18, 24, s.supplier_name, 17, bold=True, colour="#163a5f")
    pen.text(18, 31, "P.O. Box 000, Nairobi, Kenya")
    pen.text(18, 36, f"PIN: {s.supplier_pin}")
    pen.text(192, 24, _title(s), 14, bold=True, right=True)
    kind = "Credit Note" if s.doc_type == "credit_note" else "Invoice"
    pen.text(130, 34, f"{kind} No:")
    pen.text(192, 34, s.number, right=True)
    pen.text(130, 40, "Date:")
    pen.text(192, 40, f"{s.issue_date:%d/%m/%Y}", right=True)
    if s.due_date:
        pen.text(130, 46, "Due Date:")
        pen.text(192, 46, f"{s.due_date:%d/%m/%Y}", right=True)
    if s.original_number:
        pen.text(130, 46, "Original Invoice No:")
        pen.text(192, 46, s.original_number, right=True)
    pen.text(18, 54, "Bill To:", bold=True)
    pen.text(18, 60, BUYER[0])
    pen.text(18, 66, f"Buyer PIN: {s.buyer_pin or ''}")
    if s.credit_reason:
        pen.text(18, 74, f"Reason: {s.credit_reason}")
    pen.box(18, 80, 174, 8, "#e4ebf2")
    for x, label, right in (
        (20, "Description", 0),
        (118, "Qty", 1),
        (142, "Unit Price", 1),
        (160, "VAT", 1),
        (190, "Amount", 1),
    ):
        pen.text(x, 85.5, label, bold=True, right=bool(right))
    y = 95
    for line in s.lines:
        pen.text(20, y, line["name"])
        pen.text(118, y, quantity_text(line["quantity"]), right=True)
        pen.text(142, y, money(line["price"]), right=True)
        pen.text(160, y, f"{PERCENT[line['kind']]}%", right=True)
        pen.text(190, y, money(line["amount"]), right=True)
        y += 8
    pen.rule(18, 192, y)
    for label, value, bold in (
        ("Subtotal", s.subtotal, 0),
        ("VAT (16%)", s.vat, 0),
        ("Total (KES)", s.total, 1),
    ):
        y += 8
        pen.text(130, y, label, bold=bool(bold))
        pen.text(190, y, money(value), bold=bool(bold), right=True)
    _control_unit(pen, s, 18, y + 18, 160, y + 14)
    pen.text(18, 285, NOTICE, 8, colour="#666666")


def _modern(pen: _Pen, s: Sample):
    pen.box(0, 0, 210, 5, "#b5442e")
    pen.text(18, 26, _title(s).title(), 13, colour="#b5442e")
    pen.text(18, 36, s.supplier_name, 20, bold=True)
    pen.text(18, 43, f"KRA PIN {s.supplier_pin}", 9.5)
    heads = [
        ("Credit note number" if s.doc_type == "credit_note" else "Invoice number", s.number),
        ("Issue date", f"{s.issue_date.day} {s.issue_date:%B %Y}"),
    ]
    if s.due_date:
        heads.append(("Payment due", f"{s.due_date.day} {s.due_date:%B %Y}"))
    if s.original_number:
        heads.append(("Original invoice", s.original_number))
    for index, (label, value) in enumerate(heads):
        pen.text(18 + index * 52, 56, label, 8.5, colour="#666666")
        pen.text(18 + index * 52, 62, value, 11, bold=True)
    pen.text(18, 76, "Customer", 8.5, colour="#666666")
    pen.text(18, 82, BUYER[0], 11, bold=True)
    if s.buyer_pin:
        pen.text(18, 88, f"PIN {s.buyer_pin}", 9.5)
    if s.credit_reason:
        pen.text(110, 76, "Reason for credit", 8.5, colour="#666666")
        pen.text(110, 82, s.credit_reason, 11)
    for x, label, right in (
        (18, "Item", 0),
        (112, "Quantity", 1),
        (145, "Price", 1),
        (192, "Total", 1),
    ):
        pen.text(x, 104, label, 9, right=bool(right), colour="#666666")
    pen.rule(18, 192, 107, "#b5442e")
    y = 114
    for line in s.lines:
        pen.text(18, y, line["name"], 10.5)
        pen.text(112, y, quantity_text(line["quantity"]), 10.5, right=True)
        pen.text(145, y, money(line["price"]), 10.5, right=True)
        pen.text(192, y, money(line["amount"]), 10.5, right=True)
        y += 9
    pen.rule(110, 192, y, "#cccccc")
    total = "Total credit" if s.doc_type == "credit_note" else "Amount due"
    for label, value, size in (
        ("Total excluding VAT", s.subtotal, 10.5),
        ("VAT at 16%", s.vat, 10.5),
        (total, s.total, 14),
    ):
        y += 9
        pen.text(110, y, label, size, bold=size > 11)
        prefix = "KSh " if size > 11 else ""
        pen.text(192, y, prefix + money(value), size, bold=size > 11, right=True)
    _control_unit(pen, s, 52, y + 26, 18, y + 18)
    pen.text(18, 285, NOTICE, 8, colour="#666666")


def _plain(pen: _Pen, s: Sample):
    """The style of a small trader's word processor template."""
    font, bold = "Times-Roman", "Times-Bold"
    pen.canvas.setFont(bold, 18)
    pen.canvas.setFillColor(HexColor("#000000"))
    pen.canvas.drawCentredString(105 * mm, pen.height - 22 * mm, s.supplier_name.upper())
    pen.canvas.setFont(font, 11)
    pen.canvas.drawCentredString(105 * mm, pen.height - 29 * mm, "Along Sample Road, Nairobi")
    pen.canvas.drawCentredString(105 * mm, pen.height - 35 * mm, f"P.I.N. No. {s.supplier_pin}")
    pen.canvas.setFont(bold, 13)
    title = "INVOICE" if s.doc_type == "invoice" else _title(s)
    pen.canvas.drawCentredString(105 * mm, pen.height - 47 * mm, title)
    pen.text(20, 58, f"M/s: {BUYER[0]}", 11, font=font)
    pen.text(20, 65, f"Customer PIN: {s.buyer_pin or '________________'}", 11, font=font)
    pen.text(140, 58, f"No. {s.number}", 11, font=bold)
    pen.text(140, 65, f"Date {s.issue_date:%d-%m-%Y}", 11, font=font)
    if s.original_number:
        pen.text(20, 72, f"Against invoice no. {s.original_number}", 11, font=font)
        pen.text(110, 72, f"Reason: {s.credit_reason}", 11, font=font)
    pen.rule(20, 190, 78, "#000000")
    for x, label, right in (
        (22, "Qty", 0),
        (40, "Particulars", 0),
        (150, "@", 1),
        (188, "Amount KShs", 1),
    ):
        pen.text(x, 84, label, 11, right=bool(right), font=bold)
    pen.rule(20, 190, 87, "#000000")
    y = 95
    for line in s.lines:
        pen.text(22, y, quantity_text(line["quantity"]), 11, font=font)
        pen.text(40, y, line["name"], 11, font=font)
        pen.text(150, y, money(line["price"]), 11, right=True, font=font)
        pen.text(188, y, money(line["amount"]), 11, right=True, font=font)
        y += 8
    pen.rule(20, 190, y, "#000000")
    for label, value in (("Sub Total", s.subtotal), ("V.A.T.", s.vat), ("TOTAL", s.total)):
        y += 8
        pen.text(120, y, label, 11, font=bold)
        pen.text(188, y, money(value), 11, right=True, font=bold)
    _control_unit(pen, s, 20, y + 20, 155, y + 14)
    pen.text(20, 285, NOTICE, 8, colour="#444444")


def _till(pen: _Pen, s: Sample):
    font, bold = "Courier", "Courier-Bold"

    def centre(y, value, size=8.5, face=font):
        pen.canvas.setFont(face, size)
        pen.canvas.setFillColor(HexColor("#1b1b1b"))
        pen.canvas.drawCentredString(40 * mm, pen.height - y * mm, value)

    centre(10, s.supplier_name.upper(), 11.5, bold)
    centre(15, "Sample Road, Nairobi")
    centre(20, f"PIN: {s.supplier_pin}")
    centre(27, _title(s), 10, bold)
    pen.text(6, 34, f"Receipt No: {s.number}", 8.5, font=font)
    pen.text(6, 39, f"Date: {s.issue_date:%d/%m/%Y}", 8.5, font=font)
    pen.text(6, 44, f"Buyer PIN: {s.buyer_pin or ''}", 8.5, font=font)
    pen.rule(6, 74, 47, dash=(2, 2))
    pen.text(6, 51, "ITEM", 8.5, font=bold)
    pen.text(74, 51, "AMOUNT", 8.5, right=True, font=bold)
    y = 57
    codes = {"standard": "16%", "reduced": "8%", "zero": "0%", "exempt": "EX"}
    for line in s.lines:
        pen.text(6, y, line["name"], 8.5, font=font)
        pen.text(
            6,
            y + 4.2,
            f"{quantity_text(line['quantity'])} x {money(line['price'])}",
            8.5,
            font=font,
        )
        pen.text(50, y + 4.2, codes[line["kind"]], 8.5, font=font)
        pen.text(74, y + 4.2, money(line["amount"]), 8.5, right=True, font=font)
        y += 9
    pen.rule(6, 74, y - 1, dash=(2, 2))
    rows = [("SUBTOTAL", s.subtotal)]
    for percent, kind in ((16, "standard"), (8, "reduced")):
        vat = sum((line["vat"] for line in s.lines if line["kind"] == kind), Decimal(0))
        if vat:
            rows.append((f"VAT {percent}%", vat))
    if len(rows) == 1:
        rows.append(("VAT", Decimal(0)))
    for label, value in rows:
        y += 5
        pen.text(6, y, label, 8.5, font=font)
        pen.text(74, y, money(value), 8.5, right=True, font=font)
    y += 7
    pen.text(6, y, "TOTAL KES", 11, font=bold)
    pen.text(74, y, money(s.total), 11, right=True, font=bold)
    y += 7
    if s.original_number:
        pen.text(6, y, f"Original receipt no: {s.original_number}", 8.5, font=font)
    elif s.payment_method:
        pen.text(6, y, f"Paid by: {s.payment_method}", 8.5, font=font)
        if s.mpesa_code:
            y += 5
            pen.text(6, y, f"M-Pesa code: {s.mpesa_code}", 8.5, font=font)
    _control_unit(pen, s, 6, y + 9, 25, y + 32)
    centre(pen.height / mm - 9, "Sample document.", 7.5)
    centre(pen.height / mm - 5, "All details are made up.", 7.5)


def _render(pdf_bytes: bytes, scale: float) -> Image.Image:
    pdf = pdfium.PdfDocument(pdf_bytes)
    image = pdf[0].render(scale=scale).to_pil().convert("RGB")
    pdf.close()
    return image


def as_scan(pdf_bytes: bytes, rng: random.Random) -> bytes:
    """An image-only PDF: slightly crooked and grey, like an office scanner."""
    page = _render(pdf_bytes, 2.4).convert("L")
    page = page.rotate(rng.uniform(-0.8, 0.8), expand=False, fillcolor=250, resample=3)
    noise = np.random.default_rng(rng.randrange(10**6)).normal(0, 6, (page.height, page.width))
    page = Image.fromarray(np.clip(np.asarray(page) + noise - 4, 0, 255).astype("uint8"))
    buffer = io.BytesIO()
    page.save(buffer, "PDF", resolution=172, quality=70)
    return buffer.getvalue()


def as_photo(pdf_bytes: bytes, rng: random.Random) -> bytes:
    """A receipt photographed on a desk: tilted, unevenly lit and a little soft."""
    receipt = _render(pdf_bytes, 4.2)
    width, height = int(receipt.width * 1.25), int(receipt.height * 1.12)
    desk = Image.new("RGB", (width, height), rng.choice(["#6b5644", "#4d5a5e", "#7a7468"]))
    mask = Image.new("L", receipt.size, 255)
    angle = rng.uniform(-3, 3)
    turned = receipt.rotate(angle, expand=True, resample=3)
    place = ((width - turned.width) // 2, (height - turned.height) // 2)
    desk.paste(turned, place, mask.rotate(angle, expand=True))
    light = np.linspace(rng.uniform(0.72, 0.88), 1.0, width)[None, :, None]
    noise = np.random.default_rng(rng.randrange(10**6)).normal(0, 5, (height, width, 1))
    shot = np.clip(np.asarray(desk) * light + noise, 0, 255).astype("uint8")
    image = Image.fromarray(shot).filter(ImageFilter.GaussianBlur(0.8))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=82)
    return buffer.getvalue()


def draw(sample: Sample, rng: random.Random) -> tuple[str, bytes]:
    pdf_bytes = draw_pdf(sample)
    stem = f"{sample.supplier_name.split()[0].lower()}-{sample.number.replace('/', '-').lower()}"
    if sample.medium == "photo":
        return f"{stem}.jpg", as_photo(pdf_bytes, rng)
    if sample.medium == "scan":
        return f"{stem}-scan.pdf", as_scan(pdf_bytes, rng)
    return f"{stem}.pdf", pdf_bytes


def write_samples(samples: list[Sample], folder: Path, seed: int = 7) -> None:
    rng = random.Random(seed)
    folder.mkdir(parents=True, exist_ok=True)
    answers = {}
    for sample in samples:
        name, data = draw(sample, rng)
        (folder / name).write_bytes(data)
        answers[name] = {"medium": sample.medium, "layout": sample.layout, **sample.answers()}
    (folder / "answers.json").write_text(json.dumps(answers, indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--count", type=int, default=120)
    parser.add_argument("--out", type=Path, default=Path("samples/generated"))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 23))
    parser.add_argument("--seed", type=int, default=7)
    options = parser.parse_args()
    samples = make_samples(options.count, options.end, seed=options.seed)
    write_samples(samples, options.out, options.seed)
    print(f"Wrote {len(samples)} documents and answers.json to {options.out}")


if __name__ == "__main__":
    main()
