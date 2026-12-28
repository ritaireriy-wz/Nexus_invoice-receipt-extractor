"""Finds the fields with layout rules, on this computer, at no cost.

It looks for the labels printed on Kenyan invoices and till receipts ("Invoice No", "PIN",
"VAT 16%") and takes the value beside or below each one. When it can't find a value it returns
None, so the reviewer sees a blank to fill in rather than a guess.
"""

import re
from decimal import Decimal

from app.extraction.base import ExtractedDocument, ExtractedLine, Reading, Result, Segment
from app.money import to_date, to_decimal

I = re.IGNORECASE  # noqa: E741

MONEY = re.compile(r"-?\(?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}\)?(?!\d|%)")
DATE = re.compile(
    r"\d{4}-\d{2}-\d{2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}"
    r"|\d{1,2}(?:st|nd|rd|th)?[ -][A-Za-z]{3,9},?[ -]\d{2,4}|[A-Za-z]{3,9} \d{1,2},? \d{4}"
)
PIN_LIKE = re.compile(r"\b[A-Z](?=\S*\d{5})[0-9OIL]{9}[A-Z]\b")
CU_NUMBER = re.compile(r"\bK\s?RA\s?[A-Z]{2,4}[0-9O]{6,}\s?[/\\]\s?\d+", I)

NUMBER_WORD = r"(?:no|num|number|#|№)\b\.?"
LABELS = {
    "number": [
        rf"(?:tax )?invoice\s*(?:{NUMBER_WORD}|#)",
        rf"inv\s*\.?\s*(?:{NUMBER_WORD}|#)",
        rf"credit note\s*(?:{NUMBER_WORD}|#)",
        rf"(?:receipt|rcpt|cash sale|bill)\s*(?:{NUMBER_WORD}|#)",
        r"(?:document|doc)\s*(?:no|number|ref)\b\.?",
        r"no\b\.?",
    ],
    "issue_date": [
        r"(?:invoice|receipt|issue|credit note|document|tax) date",
        r"date(?: of issue| issued)?(?: ?& ?time)?(?!\w)",
        r"issued(?: on)?",
    ],
    "due_date": [r"(?:payment )?due(?: date| on| by)?(?!\w)", r"pay(?:ment)? by"],
    "original_number": [
        rf"(?:original|orig\.?|against|ref(?:erence)?|relates to|for)\s*(?:tax )?inv(?:oice)?\s*"
        rf"(?:{NUMBER_WORD}|#)?",
        r"credited invoice",
    ],
    "credit_reason": [r"reason(?: for (?:credit|issue|return))?"],
    "payment_method": [r"(?:payment (?:method|mode|type)|paid (?:by|via|with)|mode of payment)"],
    "mpesa_code": [r"m-?pesa\s*(?:transaction\s*)?(?:code|ref(?:erence)?|no|id|receipt)\b\.?"],
}
TOTAL = [
    r"(?:grand total|total (?:amount )?(?:due|payable)|invoice total|amount (?:due|payable)"
    r"|total credit(?:ed)?|balance due)",
    r"total (?:\(?(?:kes|kshs?|usd|eur|gbp)\)?|incl\w*.*|amount)",
    r"total(?!\s*(?:vat|tax|excl|items|qty|before|discount))\b",
]
SUBTOTAL = [
    r"sub[\s-]*total",
    r"total (?:excl\w*|before (?:vat|tax)).*",
    r"(?:taxable (?:amount|value)|net amount|amount before (?:vat|tax))",
]
VAT = [r"total (?:vat|tax)\b", r"(?:vat|v\.a\.t\.?|tax)(?: amount)?(?![a-z])"]
DISCOUNT = [r"(?:less )?(?:trade )?discount"]

OTHER_TITLE = re.compile(
    r"^(?:proforma|pro-forma|quotation|quote|estimate|delivery note|purchase order|"
    r"statement(?: of account)?|payment voucher|training)\b",
    I,
)
TITLE = re.compile(
    r"^(?:tax |e-?tims |cash |sales |fiscal )*(?:credit note|invoice|receipt|cash sale)s?$", I
)
BUYER = re.compile(
    r"\b(?:buyer|customer|client|bill(?:ed)? to|sold to|invoice to|your pin|deliver to)", I
)
SELLER = re.compile(r"^(?:from|supplier|seller|vendor|issued by)\s*:?\s*(.*)$", I)
CURRENCY = re.compile(r"\b(KES|KSHS?|USD|EUR|GBP|UGX|TZS)\b", I)
PAYMENT = re.compile(r"^(m-?pesa|cash|visa|mastercard|card|cheque|bank transfer)\b", I)
TILL_LINE = re.compile(r"([\d.]+)\s*[x×@*]\s*([\d,]+\.\d{2})", I)
TABLE_END = re.compile(r"^(?:sub|total|vat|tax|grand|amount due|discount|less|net|items?:)", I)


class LocalExtractor:
    name = "local"

    def extract(self, path, reading: Reading) -> Result:
        return Result(_Page(reading.rows).document(), self.name)


class _Page:
    def __init__(self, rows: list[list[Segment]]):
        self.rows = rows

    def document(self) -> ExtractedDocument:
        doc_type = self.doc_type()
        supplier_pin, buyer_pin = self.pins()
        number = self.labelled("number", _reference)
        issue_date = self.labelled("issue_date", _date)
        due_date = self.labelled("due_date", _date)
        lines = self.line_items()
        is_credit = doc_type == "credit_note"
        cu_number = CU_NUMBER.search("\n".join(s.text for row in self.rows for s in row))
        return ExtractedDocument(
            doc_type=doc_type,
            supplier_name=self.supplier(),
            supplier_pin=supplier_pin,
            buyer_pin=buyer_pin,
            number=number,
            issue_date=issue_date,
            due_date=due_date,
            currency=self.currency(),
            subtotal=self.amount(SUBTOTAL),
            discount=self.amount(DISCOUNT),
            vat=self.vat(),
            total=self.amount(TOTAL),
            etims_number=_tidy_cu(cu_number.group()) if cu_number else None,
            etims_time=self.control_unit_time(),
            payment_method=self.payment() if doc_type == "receipt" else None,
            mpesa_code=self.labelled("mpesa_code", _mpesa),
            original_number=self.labelled("original_number", _reference) if is_credit else None,
            credit_reason=self.labelled("credit_reason", _words) if is_credit else None,
            line_items=lines,
        )

    # Labels and their values

    def labelled(self, field: str, parse):
        """The first value that parses, beside or below one of the field's labels."""
        for pattern in LABELS[field]:
            label = re.compile(rf"^{pattern}\s*[:.\-]*\s*(?P<rest>.*)$", I)
            for r, row in enumerate(self.rows):
                for s, segment in enumerate(row):
                    match = label.match(segment.text)
                    if not match:
                        continue
                    if match["rest"]:
                        candidates = [match["rest"]]
                    else:
                        candidates = [n.text.lstrip(": ") for n in row[s + 1 : s + 2]]
                        # Beside wins, unless the neighbour is a label heading its own column.
                        below = self.below(r, segment)
                        if below:
                            candidates.append(below.text)
                    for text in candidates:
                        if (value := parse(text)) is not None:
                            return value
        return None

    def below(self, r: int, segment: Segment) -> Segment | None:
        for row in self.rows[r + 1 : r + 2]:
            if row[0].y0 - segment.y1 > 2.5 * segment.height:
                return None
            for other in row:
                if other.x0 < segment.x1 and other.x1 > segment.x0:
                    return other
        return None

    def amount(self, patterns: list[str]) -> str | None:
        for pattern in patterns:
            found = self.amounts(pattern)
            if found:
                # Totals come last on a page, after any table heading or carried-forward figure.
                return found[-1]
        return None

    def amounts(self, pattern: str) -> list[str]:
        label = re.compile(rf"^{pattern}", I)
        found = []
        for r, row in enumerate(self.rows):
            for s, segment in enumerate(row):
                if not label.match(segment.text):
                    continue
                values = MONEY.findall(" ".join(n.text for n in row[s:]))
                if not values and s == len(row) - 1:
                    below = self.below(r, segment)
                    if below and MONEY.fullmatch(CURRENCY.sub("", below.text).strip()):
                        values = [below.text]
                if values:
                    number = to_decimal(values[-1])
                    if number is not None:
                        found.append(str(abs(number)))
                break
        return found

    def vat(self) -> str | None:
        totals = self.amounts(VAT[0])
        if totals:
            return totals[-1]
        # Documents that mix rates print one VAT row for each rate.
        parts = self.amounts(VAT[1])
        return str(sum(Decimal(p) for p in parts)) if parts else None

    # Document type and parties

    def doc_type(self) -> str:
        texts = [s.text for row in self.rows[:14] for s in row]
        if any(OTHER_TITLE.match(t) for t in texts):
            return "other"
        titles = [t.lower() for t in texts if TITLE.match(t)]
        everything = " ".join(texts).lower()
        if any("credit note" in t for t in titles) or "credit note" in everything:
            return "credit_note"
        if any("receipt" in t or "cash sale" in t for t in titles):
            return "receipt"
        if any("invoice" in t for t in titles) or "invoice" in everything:
            return "invoice"
        return "receipt" if "receipt" in everything else "other"

    def supplier(self) -> str | None:
        for r, row in enumerate(self.rows[:12]):
            for segment in row:
                if match := SELLER.match(segment.text):
                    below = self.below(r, segment)
                    name = match[1] or (below.text if below else "")
                    if name:
                        return name
        # Otherwise the largest text at the top of the page that isn't the document's title.
        candidates = [
            s
            for row in self.rows[:6]
            for s in row
            if re.search(r"[A-Za-z]{3}", s.text)
            and not TITLE.match(s.text)
            and not BUYER.search(s.text)
            and not re.search(r"\bpin\b|\btel\b|@|\d{4,}|sample document|:", s.text, I)
        ]
        if not candidates:
            return None
        tallest = max(s.height for s in candidates)
        return next(s.text for s in candidates if s.height >= 0.88 * tallest)

    def pins(self) -> tuple[str | None, str | None]:
        supplier = buyer = None
        buyer_block: Segment | None = None
        for row in self.rows:
            for s, segment in enumerate(row):
                heading = BUYER.search(segment.text)
                if heading:
                    buyer_block = segment
                match = PIN_LIKE.search(segment.text.upper())
                if not match:
                    continue
                pin = _tidy_pin(match.group())
                before = row[s - 1].text if s else ""
                in_block = (
                    buyer_block is not None
                    and segment.x0 < buyer_block.x1 + 40
                    and segment.x1 > buyer_block.x0
                    and segment.y0 - buyer_block.y1 < 7 * segment.height
                )
                if heading or BUYER.search(before) or in_block:
                    buyer = buyer or pin
                else:
                    supplier = supplier or pin
        return supplier, buyer

    def currency(self) -> str | None:
        for row in self.rows:
            for segment in row:
                if match := CURRENCY.search(segment.text):
                    code = match[1].upper()
                    return "KES" if code.startswith("KSH") else code
        return None

    def control_unit_time(self) -> str | None:
        for r, row in enumerate(self.rows):
            if re.search(r"\bS?CU information|control unit", " ".join(s.text for s in row), I):
                nearby = "\n".join(s.text for near in self.rows[r : r + 6] for s in near)
                match = re.search(r"\d{2}[/-]\d{2}[/-]\d{4}\s*\d{2}:\d{2}(?::\d{2})?", nearby)
                return match.group() if match else None
        return None

    def payment(self) -> str | None:
        labelled = self.labelled("payment_method", _words)
        if labelled:
            return labelled
        for row in self.rows[len(self.rows) // 3 :]:
            if match := PAYMENT.match(row[0].text):
                name = match[1].lower().replace("-", "")
                return "M-Pesa" if name == "mpesa" else match[1].capitalize()
        return None

    # Line items

    def line_items(self) -> list[ExtractedLine]:
        for r, row in enumerate(self.rows):
            heading = " ".join(s.text for s in row).lower()
            if re.search(r"\b(description|item|particulars|details)\b", heading) and re.search(
                r"\b(amount|total|price)\b", heading
            ):
                return self.table_lines(r + 1)
        # Till receipts may have no readable heading, so start from the first "2 x 180.00".
        for r, row in enumerate(self.rows):
            if TILL_LINE.search(" ".join(s.text for s in row)):
                return self.table_lines(max(r - 1, 0))
        return []

    def table_lines(self, start: int) -> list[ExtractedLine]:
        lines: list[ExtractedLine] = []
        description = None
        for row in self.rows[start:]:
            text = " ".join(s.text for s in row)
            if TABLE_END.match(text) and not re.search(r"\d\s*[x×@]\s*\d", text):
                break
            money = MONEY.findall(text)
            words = re.sub(r"^\d{1,3}[.)]?\s+(?=[A-Za-z])", "", row[0].text)
            till = TILL_LINE.search(text)
            if till and money:
                # Till style: the name on one line, "2 x 180.00  360.00" on the next.
                name = text[: till.start()].strip(" -") or description
                amount = money[-1] if len(money) > 1 else None
                lines.append(_line(name, till[1], till[2], amount, text[till.end() :]))
                description = None
            elif len(money) >= 2:
                if not re.search("[A-Za-z]", words) and len(row) > 1:
                    words = row[1].text
                before = text[: text.find(money[-2])]
                quantities = re.findall(r"(?<![\w.,])\d[\d,]*(?:\.\d+)?(?![\w.,%])", before)
                quantity = quantities[-1] if quantities else None
                # A number that belongs to the description isn't a quantity.
                if quantity and len(row) > 2 and quantity in words.split():
                    quantity = next((s.text for s in row if s.text == quantity), None)
                lines.append(_line(words, quantity, money[-2], money[-1], text))
                description = None
            elif not money:
                description = words
        return lines


def _line(name, quantity, price, amount, rate_text) -> ExtractedLine:
    kind = None
    if re.search(r"\b16(?:\.0+)?\s*%", rate_text):
        kind = "standard"
    elif re.search(r"\b8(?:\.0+)?\s*%", rate_text):
        kind = "reduced"
    elif re.search(r"\bexempt\b|\bEX\b", rate_text):
        kind = "exempt"
    elif re.search(r"(?<!\d)0(?:\.0+)?\s*%|zero", rate_text, I):
        kind = "zero"
    number = [str(to_decimal(v)) if to_decimal(v) is not None else None for v in (price, amount)]
    return ExtractedLine(
        description=name or None,
        quantity=str(to_decimal(quantity)) if to_decimal(quantity) is not None else None,
        unit_price=number[0],
        amount=number[1],
        vat_kind=kind,
    )


def _reference(text: str) -> str | None:
    """An invoice number: a short code with at least one digit in it."""
    match = re.match(r"[#:\s]*([A-Za-z0-9][A-Za-z0-9/\-_.]{0,40})", text)
    if match and re.search(r"\d", match[1]) and not DATE.fullmatch(match[1]):
        return match[1].rstrip(".")
    return None


def _date(text: str) -> str | None:
    match = DATE.search(text)
    value = to_date(match.group()) if match else None
    return value.isoformat() if value else None


def _words(text: str) -> str | None:
    return text.strip()[:300] if re.search(r"[A-Za-z]{3}", text) else None


def _mpesa(text: str) -> str | None:
    match = re.match(r"\s*([A-Z0-9]{10})\b", text.upper())
    return match[1] if match and re.search(r"\d", match[1]) else None


def _tidy_pin(pin: str) -> str:
    """The middle nine are always digits, so a scanned O or I there is a 0 or 1."""
    return pin[0] + pin[1:10].translate(str.maketrans("OIL", "011")) + pin[10]


def _tidy_cu(text: str) -> str:
    return re.sub(r"\s", "", text).upper().replace("\\", "/")
