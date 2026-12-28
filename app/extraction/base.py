"""The fixed shape every extractor must return."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel, Field


class ExtractedLine(BaseModel):
    description: str | None = Field(description="Item description as printed")
    quantity: str | None = Field(description="Plain number, such as 2 or 1.5")
    unit_price: str | None = Field(description="Plain number without currency or commas")
    amount: str | None = Field(description="Line amount, plain number")
    vat_kind: Literal["standard", "reduced", "zero", "exempt"] | None = Field(
        description="standard for 16%, reduced for 8%, zero for zero-rated, exempt for exempt "
        "or non-VAT. null when the line does not say."
    )


class ExtractedDocument(BaseModel):
    """Values are text as read. They are parsed and checked later, never trusted as they are."""

    doc_type: Literal["invoice", "receipt", "credit_note", "other"] = Field(
        description="other covers quotations, proforma invoices, delivery notes and statements"
    )
    supplier_name: str | None = Field(description="The business that issued the document")
    supplier_pin: str | None = Field(description="KRA PIN of the supplier")
    buyer_pin: str | None = Field(description="KRA PIN of the customer, null if blank")
    number: str | None = Field(description="Invoice, receipt or credit note number")
    issue_date: str | None = Field(description="YYYY-MM-DD. Printed dates put the day first.")
    due_date: str | None = Field(description="YYYY-MM-DD")
    currency: str | None = Field(description="Three-letter code. KSh and Kshs mean KES.")
    subtotal: str | None = Field(description="Amount before VAT, positive plain number")
    discount: str | None = Field(description="Discount on the whole document, positive")
    vat: str | None = Field(description="Total VAT, positive plain number")
    total: str | None = Field(description="Total including VAT, positive plain number")
    etims_number: str | None = Field(
        description="KRA control unit (CU or SCU) invoice number, for example KRACU0400000001/12"
    )
    etims_time: str | None = Field(description="Date and time in the control unit section")
    payment_method: str | None = Field(description="Receipts only")
    mpesa_code: str | None = Field(description="M-Pesa transaction code")
    original_number: str | None = Field(
        description="Credit notes only: the invoice number being credited"
    )
    credit_reason: str | None = Field(description="Credit notes only: the reason given")
    line_items: list[ExtractedLine]


@dataclass
class Segment:
    """A run of text and where it sits on the page."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def middle(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass
class Reading:
    """The document's own text, read on this computer."""

    rows: list[list[Segment]] = field(default_factory=list)
    qr_url: str | None = None
    used_ocr: bool = False

    @property
    def text(self) -> str:
        return "\n".join("   ".join(s.text for s in row) for row in self.rows)


@dataclass
class Result:
    document: ExtractedDocument
    extractor: str
    cost_usd: Decimal = Decimal(0)


class Extractor(Protocol):
    def extract(self, path, reading: Reading) -> Result: ...
