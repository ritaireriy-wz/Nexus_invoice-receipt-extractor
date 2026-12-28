"""Kenyan tax details: VAT rates by date, KRA PINs and eTIMS links.

Rates live in tax_rates.json with start and end dates. To change a rate, end the old entry and
add a new one: older invoices keep the rate that applied on their own date.
"""

import json
import re
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

VAT_KINDS = {
    "standard": "Standard rate",
    "reduced": "Reduced rate (fuel)",
    "zero": "Zero-rated",
    "exempt": "Exempt",
}
PIN_PATTERN = re.compile(r"^[A-Z]\d{9}[A-Z]$")


@lru_cache
def _rates() -> dict:
    return json.loads((Path(__file__).parent / "tax_rates.json").read_text())


def vat_percent(kind: str, on: date) -> Decimal | None:
    """The percentage for a kind of supply on a date, or None if no rate applied then."""
    for entry in _rates().get(kind, []):
        ended = entry["to"] and on > date.fromisoformat(entry["to"])
        if on >= date.fromisoformat(entry["from"]) and not ended:
            return Decimal(entry["percent"])
    return None


def valid_pin(pin: str | None) -> bool:
    return bool(pin and PIN_PATTERN.match(pin))


def is_kra_link(url: str | None) -> bool:
    """True only for an https address on KRA's own site.

    The link comes from the QR code on an uploaded document, so it could point anywhere.
    """
    if not url:
        return False
    try:
        parts = urlparse(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    return parts.scheme == "https" and (host == "kra.go.ke" or host.endswith(".kra.go.ke"))


def next_vat_date(today: date, due_day: int) -> date:
    """The next monthly VAT return date (the 20th of the month)."""
    if today.day <= due_day:
        return today.replace(day=due_day)
    if today.month == 12:
        return date(today.year + 1, 1, due_day)
    return date(today.year, today.month + 1, due_day)
