from datetime import date
from decimal import Decimal

import pytest
from conftest import PIN, sample

from app.db import new_session
from app.documents import claim_next, process
from app.models import Document
from app.tax import is_kra_link, next_vat_date, vat_percent
from app.worker import drain, recover


def test_clean_invoice_has_no_warnings_and_can_be_approved(owner):
    [document] = owner.upload(sample())
    data = owner.read(document)
    assert data["status"] == "needs_review"
    assert data["checks"] == []
    assert data["evidence"] == "complete"
    assert owner.approve(document, accept=False).status_code == 200
    assert owner.read(document)["status"] == "approved"


def test_one_bad_file_does_not_stop_the_batch(owner):
    from samples.generate import draw_pdf

    files = [
        ("files", ("notes.txt", b"hello", "text/plain")),
        ("files", ("empty.pdf", b"", "application/pdf")),
        ("files", ("good.pdf", draw_pdf(sample()), "application/pdf")),
    ]
    results = owner.http.post("/api/documents", files=files).json()["files"]
    assert "not supported" in results[0]["error"]
    assert "empty" in results[1]["error"]
    assert results[2]["status"] == "queued"


def test_warnings_must_be_accepted(owner):
    [document] = owner.upload(sample(buyer_pin=None))
    assert "Your KRA PIN is missing" in owner.messages(document)
    assert owner.approve(document, accept=False).status_code == 409
    assert owner.approve(document).status_code == 200


def test_wrong_buyer_pin_and_wrong_total_are_flagged(owner):
    [document] = owner.upload(sample(buyer_pin="P000000999Z", wrong_total=Decimal(900)))
    messages = owner.messages(document)
    assert f"not your business PIN ({PIN})" in messages
    assert "come to 14,500.00, not 15,400.00" in messages


def test_blank_total_blocks_approval_even_when_warnings_are_accepted(owner):
    [document] = owner.upload(sample())
    assert owner.correct(document, total="").status_code == 200
    assert owner.approve(document).status_code == 409


def test_corrections_run_the_checks_again_and_are_kept_in_the_history(owner):
    [document] = owner.upload(sample(wrong_total=Decimal(900)))
    data = owner.correct(document, total="14,500.00").json()
    assert data["checks"] == []
    entry = owner.http.get(f"/api/documents/{document}/history").json()["history"][0]
    assert (entry["who"], entry["field"]) == ("Amani", "Total")
    assert (entry["old"], entry["new"]) == ("15,400.00", "14,500.00")


@pytest.mark.parametrize(
    ("field", "value"),
    [("total", "lots"), ("total", "-5"), ("issue_date", "32/01/2026"), ("doc_type", "poem"),
     ("category", "Yachts"), ("status", "approved"), ("evidence", "complete")],
)  # fmt: skip
def test_bad_corrections_are_refused(owner, field, value):
    [document] = owner.upload(sample())
    response = owner.correct(document, **{field: value})
    assert response.status_code == 422
    assert field in response.json()["detail"]


def test_line_items_can_be_corrected(owner):
    [document] = owner.upload(sample())
    line = {"description": "Cement", "quantity": "2", "unit_price": "6250", "amount": "12,000"}
    data = owner.correct(document, line_items=[line, {}]).json()
    assert len(data["line_items"]) == 1
    messages = " ".join(c["message"] for c in data["checks"])
    assert "quantity times price is 12,500.00, not 12,000.00" in messages


def test_duplicates_are_flagged_by_file_and_by_number(owner):
    [first] = owner.upload(sample())
    [same_file] = owner.upload(sample())
    [same_number] = owner.upload(sample(amount=900))
    assert "same file" in owner.messages(same_file)
    assert "already recorded" in owner.messages(same_number)
    assert first


def test_another_supplier_may_use_the_same_number(owner):
    owner.upload(sample())
    [other] = owner.upload(sample(supplier_name="Pwani Paints Ltd", supplier_pin="P000000102C"))
    assert "duplicate" not in owner.messages(other)


def test_approved_documents_are_locked_until_reopened(owner):
    [document] = owner.upload(sample())
    owner.approve(document)
    assert owner.correct(document, number="X1").status_code == 409
    assert owner.approve(document).status_code == 409
    owner.http.post(f"/api/documents/{document}/reopen")
    assert owner.correct(document, number="X1").status_code == 200


def test_excluded_expenses_need_no_etims_details(owner):
    [document] = owner.upload(sample(etims_number=None, buyer_pin=None))
    data = owner.correct(document, exclusion_reason="Interest").json()
    assert (data["evidence"], data["checks"]) == ("excluded", [])


def test_other_documents_cannot_be_approved(owner):
    [document] = owner.upload(sample(title="PROFORMA INVOICE"))
    assert owner.read(document)["doc_type"] == "other"
    assert owner.approve(document).status_code == 409


def test_category_and_spelling_follow_the_last_approved_document(owner):
    [first] = owner.upload(sample())
    owner.correct(first, category="Stock for sale", supplier_name="Mlima cement distributors")
    owner.approve(first)
    [second] = owner.upload(sample("INV-2"))
    data = owner.read(second)
    assert data["category"] == "Stock for sale"
    assert data["supplier_name"] == "Mlima cement distributors"


# Credit notes


def credit(number="CN-1", amount=2500, original="INV-1"):
    return sample(
        number, amount, doc_type="credit_note", original_number=original, credit_reason="Returned"
    )


def test_credit_note_must_be_linked_or_marked_before_approval(owner):
    [_invoice, note] = owner.upload(sample(), credit())
    assert owner.approve(note).status_code == 409
    owner.correct(note, original_not_held=True)
    assert owner.approve(note).status_code == 200


def test_credit_note_reduces_spending_and_vat(owner):
    invoice, note = owner.upload(sample(), credit())
    owner.correct(note, original_id=invoice)
    owner.approve(invoice)
    owner.approve(note)
    figures = owner.dashboard()
    assert Decimal(figures["purchases"]) == Decimal("11600.00")
    assert Decimal(figures["vat"]) == Decimal("1600.00")
    assert Decimal(figures["credits"]) == Decimal("2900.00")


def test_credits_are_added_together_before_comparing_with_the_invoice(owner):
    invoice, one, two = owner.upload(sample(), credit("CN-1", 8000), credit("CN-2", 8000))
    owner.correct(one, original_id=invoice)
    assert "more than its total" not in owner.messages(one)
    owner.correct(two, original_id=invoice)
    assert "18,560.00, more than its total of 14,500.00" in owner.messages(two)


def test_a_credit_note_cannot_credit_itself_or_another_credit_note(owner):
    one, two = owner.upload(credit("CN-1"), credit("CN-2"))
    assert owner.correct(one, original_id=one).status_code == 422
    assert owner.correct(one, original_id=two).status_code == 422


# Background work


class Broken:
    def extract(self, path, reading):
        raise RuntimeError("model fell over")


def test_a_failing_document_is_tried_three_times_then_can_be_retried(owner):
    [document] = owner.upload(sample(), read=False)
    assert drain(Broken()) == 3
    data = owner.read(document)
    assert (data["status"], data["error"]) == ("failed", "model fell over")
    owner.http.post(f"/api/documents/{document}/retry")
    drain()
    assert owner.read(document)["status"] == "needs_review"


def test_work_interrupted_by_a_restart_is_picked_up_again(owner):
    [document] = owner.upload(sample(), read=False)
    with new_session() as session:
        assert claim_next(session).id == document
        assert claim_next(session) is None
    recover()
    drain()
    assert owner.read(document)["status"] == "needs_review"


def test_a_value_that_is_not_on_the_page_is_flagged(owner):
    from app.extraction.base import Result
    from app.extraction.local import LocalExtractor

    class Inventive(LocalExtractor):
        def extract(self, path, reading):
            document = super().extract(path, reading).document
            return Result(document.model_copy(update={"number": "INV-777"}), "claude-test")

    [document] = owner.upload(sample(), read=False)
    with new_session() as session:
        process(session, claim_next(session), Inventive())
    assert "could not be matched to the text" in owner.messages(document)
    with new_session() as session:
        assert session.get(Document, document).extractor == "claude-test"


# Tax rules


def test_vat_rates_depend_on_the_date():
    assert vat_percent("standard", date(2026, 11, 1)) == 16
    assert vat_percent("reduced", date(2026, 11, 1)) == 8
    assert vat_percent("reduced", date(2025, 11, 1)) is None


@pytest.mark.parametrize(
    ("url", "ok"),
    [("https://etims.kra.go.ke/x?Data=1", True), ("https://itax.kra.go.ke/x", True),
     ("http://etims.kra.go.ke/x", False), ("https://etims.kra.go.ke.evil.com/", False),
     ("https://evilkra.go.ke/", False), ("https://kra.go.ke@evil.com/", False),
     ("javascript:alert(1)", False), ("https://[", False), (None, False)],
)  # fmt: skip
def test_only_kras_own_site_counts_as_a_kra_link(url, ok):
    assert is_kra_link(url) is ok


def test_next_vat_date():
    assert next_vat_date(date(2026, 12, 20), 20) == date(2026, 12, 20)
    assert next_vat_date(date(2026, 12, 28), 20) == date(2027, 1, 20)
