"""Conversions between typed text, whole cents and Decimal."""

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

MAX_CENTS = 10**15


def to_decimal(value) -> Decimal | None:
    """Reads "KES 1,234.50", "1234.5" or "(250.00)". Returns None when it isn't a number."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        text = str(value)
    else:
        text = re.sub(r"(?i)\b(kes|kshs?|usd|eur|gbp)\b\.?|/=|/-|[\s,$€£]", "", str(value))
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    if not re.fullmatch(r"[-+]?\d*\.?\d+", text):
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return -number if negative else number


def to_cents(value) -> int | None:
    number = to_decimal(value)
    if number is None:
        return None
    cents = int((number * 100).to_integral_value(rounding="ROUND_HALF_UP"))
    return cents if abs(cents) <= MAX_CENTS else None


def to_thousandths(value) -> int | None:
    number = to_decimal(value)
    if number is None or abs(number) > 10**9:
        return None
    return int((number * 1000).to_integral_value(rounding="ROUND_HALF_UP"))


def from_cents(cents: int | None) -> Decimal | None:
    return None if cents is None else (Decimal(cents) / 100).quantize(Decimal("0.01"))


def format_cents(cents: int | None) -> str:
    return "" if cents is None else f"{Decimal(cents) / 100:,.2f}"


def format_quantity(thousandths: int | None) -> str:
    if thousandths is None:
        return ""
    text = f"{Decimal(thousandths) / 1000:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d %b %Y",
    "%d %B %Y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%b %d %Y",
    "%B %d %Y",
)


def to_date(value) -> date | None:
    """Reads the date styles used on Kenyan documents, where the day comes first."""
    if isinstance(value, date):
        return value
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", str(value or "").strip(), flags=re.I)
    text = re.sub(r"\s+", " ", text.replace(",", " ")).strip()
    for pattern in DATE_FORMATS:
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None
