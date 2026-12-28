import json
import random
from decimal import Decimal

import anthropic
import httpx2
import pytest
from conftest import sample

from app.checks import clean_text
from app.evaluate import KEY_FIELDS, OTHER_FIELDS, same
from app.extraction import FileProblem, render_pages, sniff_type
from app.extraction.base import ExtractedDocument, Reading
from app.extraction.claude import ClaudeExtractor, ExtractionFailed
from app.extraction.local import LocalExtractor
from app.extraction.reader import read_file
from samples.generate import SUPPLIERS, as_photo, as_scan, draw_pdf

TILL = {"layout": "till", "doc_type": "receipt", "number": "R000044"}


def extract(folder, data: bytes, extension="pdf"):
    path = folder / f"original.{extension}"
    path.write_bytes(data)
    reading = read_file(path, render_pages(data, extension, 20))
    return LocalExtractor().extract(path, reading).document, reading


def assert_matches(document, expected):
    actual = document.model_dump() | {"line_count": len(document.line_items)}
    wrong = {
        name: (expected[name], actual[name])
        for name in KEY_FIELDS + OTHER_FIELDS
        if not same(name, expected[name], actual[name])
    }
    assert not wrong


@pytest.mark.parametrize("layout", ["classic", "modern", "plain", "till"])
def test_reads_every_field_in_each_layout(folder, layout):
    item = sample(layout=layout, **({"doc_type": "receipt"} if layout == "till" else {}))
    document, reading = extract(folder, draw_pdf(item))
    assert_matches(document, item.answers())
    assert not reading.used_ocr
    assert reading.qr_url.startswith("https://etims.kra.go.ke/")


@pytest.mark.parametrize("kind", ["scan", "photo"])
def test_reads_scans_and_photos(folder, kind):
    item = sample(**(TILL if kind == "photo" else {}))
    if kind == "photo":
        document, reading = extract(folder, as_photo(draw_pdf(item), random.Random(1)), "jpg")
    else:
        document, reading = extract(folder, as_scan(draw_pdf(item), random.Random(1)))
    assert reading.used_ocr
    assert_matches(document, item.answers())


def test_credit_note_keeps_the_original_number_apart_from_its_own(folder):
    item = sample("CN-9", doc_type="credit_note", original_number="INV-4", credit_reason="Returned")
    document, _reading = extract(folder, draw_pdf(item))
    assert (document.doc_type, document.number) == ("credit_note", "CN-9")
    assert (document.original_number, document.credit_reason) == ("INV-4", "Returned")


def test_missing_details_stay_blank(folder):
    item = sample(buyer_pin=None, etims_number=None)
    document, reading = extract(folder, draw_pdf(item))
    assert document.buyer_pin is None
    assert document.etims_number is None
    assert reading.qr_url is None


def test_proforma_is_not_an_invoice(folder):
    document, _reading = extract(folder, draw_pdf(sample(title="PROFORMA INVOICE")))
    assert document.doc_type == "other"


@pytest.mark.parametrize("data", [b"", b"GIF89a....", b"<svg/>", b"PK\x03\x04"])
def test_refuses_other_file_types(data):
    with pytest.raises(FileProblem):
        sniff_type(data)


@pytest.mark.parametrize(
    ("data", "extension"), [(b"%PDF-1.4 cut off", "pdf"), (b"\xff\xd8\xff cut off", "jpg")]
)
def test_damaged_files_get_a_clear_message(data, extension):
    with pytest.raises(FileProblem, match="damaged"):
        render_pages(data, extension, 20)


def test_locked_pdf_gets_a_clear_message():
    import io

    from reportlab.pdfgen.canvas import Canvas

    buffer = io.BytesIO()
    canvas = Canvas(buffer, encrypt="secret")
    canvas.drawString(100, 100, "hidden")
    canvas.save()
    with pytest.raises(FileProblem, match="password"):
        render_pages(buffer.getvalue(), "pdf", 20)


def test_long_pdf_is_refused():
    import io

    from reportlab.pdfgen.canvas import Canvas

    buffer = io.BytesIO()
    canvas = Canvas(buffer)
    for _ in range(3):
        canvas.showPage()
    canvas.save()
    with pytest.raises(FileProblem, match="3 pages"):
        render_pages(buffer.getvalue(), "pdf", 2)


def test_scanned_pin_is_tidied():
    assert clean_text("supplier_pin", " p 000000101a ") == "P000000101A"


# The Claude extractor, against a stand-in for the service


def claude(reply: dict, status=200, seen=None) -> ClaudeExtractor:
    def answer(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx2.Response(status, json=reply)

    transport = httpx2.Client(transport=httpx2.MockTransport(answer))
    return ClaudeExtractor(
        anthropic.Anthropic(api_key="test", http_client=transport, max_retries=0)
    )


def reply(text: str, stop="end_turn") -> dict:
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
        "content": [{"type": "text", "text": text}], "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": 6000, "output_tokens": 1500},
    }  # fmt: skip


ANSWER = {name: None for name in ExtractedDocument.model_fields} | {
    "doc_type": "invoice", "supplier_name": "Mlima", "total": "14500.00", "line_items": [],
}  # fmt: skip


def test_claude_sends_the_file_and_records_the_cost(folder):
    path = folder / "original.pdf"
    path.write_bytes(draw_pdf(sample()))
    seen = []
    result = claude(reply(json.dumps(ANSWER)), seen=seen).extract(path, Reading())
    assert result.document.supplier_name == "Mlima"
    assert result.document.vat is None
    assert result.cost_usd == Decimal("0.054")
    assert seen[0]["messages"][0]["content"][0]["source"]["media_type"] == "application/pdf"
    assert seen[0]["output_config"]["format"]["type"] == "json_schema"


@pytest.mark.parametrize(
    "service",
    [
        (reply("{", stop="max_tokens"), 200),
        (reply("", stop="refusal"), 200),
        ({"type": "error", "error": {"type": "api_error", "message": "x"}}, 500),
        ({"type": "error", "error": {"type": "authentication_error", "message": "x"}}, 401),
    ],
)
def test_claude_failures_become_one_kind_of_error(folder, service):
    path = folder / "original.pdf"
    path.write_bytes(b"%PDF-")
    with pytest.raises(ExtractionFailed):
        claude(*service).extract(path, Reading())


def test_sample_suppliers_use_obviously_made_up_pins():
    assert all(supplier[1].startswith("P000000") for supplier in SUPPLIERS)
