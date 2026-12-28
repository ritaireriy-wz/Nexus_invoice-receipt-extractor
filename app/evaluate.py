"""Measures accuracy against documents whose right answers are known.

python -m app.evaluate samples/generated
"""

import argparse
import json
import time
from collections import defaultdict
from pathlib import Path

from app.checks import clean_text
from app.config import get_settings
from app.extraction import get_extractor, render_pages
from app.extraction.reader import read_file
from app.money import to_cents, to_date

# The key fields in the specification, which count towards the 95% target.
KEY_FIELDS = (
    "doc_type",
    "supplier_name",
    "number",
    "issue_date",
    "currency",
    "subtotal",
    "vat",
    "total",
)
OTHER_FIELDS = (
    "supplier_pin",
    "buyer_pin",
    "due_date",
    "etims_number",
    "original_number",
    "mpesa_code",
    "line_count",
)


def same(field: str, expected, actual) -> bool:
    if field in ("subtotal", "vat", "total"):
        return to_cents(expected) == (None if actual is None else abs(to_cents(actual) or 0))
    if field.endswith("_date"):
        return to_date(expected) == to_date(actual)
    if field in ("doc_type", "line_count"):
        return expected == actual
    left, right = clean_text(field, expected), clean_text(field, actual)
    return (left or "").casefold() == (right or "").casefold()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--extractor", choices=["local", "claude"], default="local")
    parser.add_argument("--quiet", action="store_true", help="hide the list of misses")
    options = parser.parse_args()

    answers = json.loads((options.folder / "answers.json").read_text())
    extractor = get_extractor(options.extractor)
    right, seen = defaultdict(int), defaultdict(int)
    times, cost, misses = [], 0, []
    for name, expected in answers.items():
        path = options.folder / name
        started = time.perf_counter()
        pages = render_pages(path.read_bytes(), path.suffix[1:], get_settings().max_pages)
        result = extractor.extract(path, read_file(path, pages))
        times.append(time.perf_counter() - started)
        cost += result.cost_usd
        actual = result.document.model_dump()
        actual["line_count"] = len(actual["line_items"])
        for field in KEY_FIELDS + OTHER_FIELDS:
            ok = same(field, expected[field], actual[field])
            groups = [field]
            if field in KEY_FIELDS:
                groups += ["all key fields", f"key fields, {expected['medium']}"]
            for group in groups:
                seen[group] += 1
                right[group] += ok
            if not ok:
                misses.append(f"  {name}: {field} was {expected[field]!r}, read {actual[field]!r}")

    if misses and not options.quiet:
        print("Misses:", *misses, sep="\n")
    print(f"\n{len(answers)} documents, {options.extractor} extractor")
    for group in (*KEY_FIELDS, *OTHER_FIELDS, *sorted(g for g in seen if "key fields" in g)):
        print(f"  {group:<22} {right[group]:>5}/{seen[group]:<5} {right[group] / seen[group]:6.1%}")
    times.sort()
    print(f"  seconds per document: median {times[len(times) // 2]:.1f}, slowest {times[-1]:.1f}")
    print(f"  AI cost: ${cost:.4f}")


if __name__ == "__main__":
    main()
