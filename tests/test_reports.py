import csv
import io
from datetime import datetime
from decimal import Decimal

from conftest import sample
from openpyxl import load_workbook

NOVEMBER = "from=2026-11&to=2026-11"


def workbook(person, query=NOVEMBER):
    response = person.http.post(f"/api/export?{query}")
    assert response.status_code == 200, response.text
    return load_workbook(io.BytesIO(response.content))


def column(sheet, name):
    names = [c.value for c in sheet[1]]
    return [row[names.index(name)].value for row in sheet.iter_rows(min_row=2)]


def test_only_approved_documents_are_exported(owner):
    approved, _waiting = owner.upload(sample("INV-1"), sample("INV-2"))
    owner.approve(approved)
    assert column(workbook(owner)["Documents"], "Number") == ["INV-1"]
    assert owner.read(approved)["status"] == "exported"


def test_nothing_approved_gives_a_message_not_an_empty_file(owner):
    owner.upload(sample())
    assert owner.http.post(f"/api/export?{NOVEMBER}").status_code == 404


def test_excel_and_dashboard_agree(owner):
    note = sample("CN-1", 2500, doc_type="credit_note", original_number="INV-1")
    ids = owner.upload(sample("INV-1"), sample("INV-2", 8000, buyer_pin=None), note)
    owner.correct(ids[2], original_id=ids[0])
    for document in ids:
        assert owner.approve(document).status_code == 200
    figures = owner.http.get(f"/api/dashboard?{NOVEMBER}").json()
    book = workbook(owner)
    assert round(Decimal(sum(column(book["Documents"], "Total"))), 2) == Decimal(
        figures["purchases"]
    )
    assert Decimal(figures["purchases"]) == Decimal("20880.00")
    vat = book["VAT purchases (KES)"]
    assert round(Decimal(sum(column(vat, "VAT"))), 2) == Decimal(figures["vat"])
    assert sum(column(vat, "Taxable amount")) == 12500 + 8000 - 2500
    assert Decimal(figures["missing"]["total"]) == Decimal("9280.00")
    assert figures["missing"]["suppliers"][0]["documents"] == 1
    # Exported documents still count.
    assert owner.http.get(f"/api/dashboard?{NOVEMBER}").json()["purchases"] == figures["purchases"]


def test_excel_has_real_dates_and_numbers(owner):
    [document] = owner.upload(sample())
    owner.approve(document)
    book = workbook(owner)
    assert column(book["Documents"], "Issue date") == [datetime(2026, 11, 12)]
    assert column(book["Documents"], "Total") == [14500]
    assert column(book["Line items"], "VAT rate") == ["16%"]


def test_text_from_a_document_cannot_become_a_formula(owner):
    [document] = owner.upload(sample())
    trick = '=HYPERLINK("http://evil.example")'
    owner.correct(document, supplier_name=trick)
    owner.approve(document)
    sheet = workbook(owner)["Documents"]
    cell = next(c for c in sheet[2] if c.value == trick)
    assert cell.data_type == "s"
    text = owner.http.post(f"/api/export?format=csv&{NOVEMBER}").content.decode("utf-8-sig")
    [row] = csv.DictReader(io.StringIO(text))
    assert row["Supplier"] == f"'{trick}"


def test_other_currencies_are_kept_apart(owner):
    shillings, dollars = owner.upload(sample("INV-1"), sample("INV-2"))
    owner.correct(dollars, currency="USD")
    owner.approve(shillings)
    owner.approve(dollars)
    figures = owner.dashboard()
    assert Decimal(figures["purchases"]) == Decimal("14500.00")
    assert figures["other_currencies"][0]["currency"] == "USD"


def test_filters_and_queue(owner):
    first, _second = owner.upload(sample("INV-1"), sample("INV-1", 900))
    assert (
        owner.dashboard()["queue"] | {"waiting": 2, "duplicates": 2} == owner.dashboard()["queue"]
    )
    owner.approve(first)
    assert owner.dashboard()["queue"]["waiting"] == 1
    assert owner.http.get("/api/dashboard?supplier=Nobody").json()["documents"] == 0
    assert owner.http.get("/api/dashboard?from=2026-13").status_code == 422


def test_time_saved_waits_for_ten_timings(owner):
    [document] = owner.upload(sample())
    body = {"accept_warnings": True, "review_seconds": 40}
    owner.http.post(f"/api/documents/{document}/approve", json=body)
    for _ in range(9):
        owner.http.post("/api/timings", json={"seconds": 400})
    assert owner.dashboard()["time_saved"]["hours"] is None
    owner.http.post("/api/timings", json={"seconds": 400})
    assert owner.dashboard()["time_saved"]["hours"] == 0.1


def test_deleting_an_invoice_removes_its_files_and_frees_its_credit_note(owner):
    note = sample("CN-1", 2500, doc_type="credit_note", original_number="INV-1")
    invoice, credit = owner.upload(sample("INV-1"), note)
    owner.correct(credit, original_id=invoice)
    assert owner.http.delete(f"/api/documents/{invoice}").status_code == 200
    assert owner.http.get(f"/api/documents/{invoice}/pages/1").status_code == 404
    assert owner.read(credit)["original_not_held"] is True


def test_changing_the_business_pin_updates_the_evidence(owner):
    [document] = owner.upload(sample())
    owner.http.patch("/api/business", json={"kra_pin": "P000000777D"})
    assert owner.read(document)["evidence"] == "missing"
    assert owner.http.patch("/api/business", json={"kra_pin": "nonsense"}).status_code == 422
