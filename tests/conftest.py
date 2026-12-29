import os
import tempfile
from datetime import date
from pathlib import Path

# Set before the app is imported, because its settings are read once.
_folder = tempfile.TemporaryDirectory(prefix="extractor-tests-")
os.environ.update(DATA_DIR=_folder.name, RUN_WORKER="false", EXTRACTOR="local")
os.environ.setdefault("DATABASE_URL", "")

import pytest
from fastapi.testclient import TestClient

from app.db import new_session
from app.main import app
from app.models import Membership, User
from app.worker import drain
from samples.generate import SUPPLIERS, Sample, draw_pdf

PIN = "P000000555B"
PASSWORD = "a-long-password"
_count = iter(range(1, 10**6))


def sample(number="INV-1", amount=12500, **changes) -> Sample:
    """An invoice for one item, 12,500 plus 2,000 VAT unless told otherwise."""
    from decimal import Decimal

    name, pin, layout, category, _items = SUPPLIERS[0]
    price = Decimal(amount)
    line = {"name": "Cement", "quantity": Decimal(1), "price": price, "amount": price,
            "kind": "standard", "vat": price * 16 / 100}  # fmt: skip
    values = {
        "doc_type": "invoice", "supplier_name": name, "supplier_pin": pin, "layout": layout,
        "category": category, "number": number, "issue_date": date(2026, 11, 12), "lines": [line],
        "etims_number": "KRACU0400000001/77", "etims_time": "12/11/2026 10:00:00",
    }  # fmt: skip
    return Sample(**(values | changes))


class Person:
    """Someone signed in, with the few calls the tests make often."""

    def __init__(self, email: str, password: str = PASSWORD):
        self.http = TestClient(app)
        self.email = email
        response = self.http.post("/api/sign-in", json={"email": email, "password": password})
        assert response.status_code == 200, response.text

    def upload(self, *samples, read=True) -> list[str]:
        files = [
            ("files", (f"{s.number.replace('/', '-')}.pdf", draw_pdf(s), "application/pdf"))
            for s in samples
        ]
        results = self.http.post("/api/documents", files=files).json()["files"]
        if read:
            drain()
        return [r["id"] for r in results]

    def read(self, document_id: str) -> dict:
        response = self.http.get(f"/api/documents/{document_id}")
        assert response.status_code == 200, response.text
        return response.json()

    def correct(self, document_id: str, **changes):
        return self.http.patch(f"/api/documents/{document_id}", json=changes)

    def approve(self, document_id: str, accept=True):
        return self.http.post(
            f"/api/documents/{document_id}/approve", json={"accept_warnings": accept}
        )

    def messages(self, document_id: str) -> str:
        return " ".join(c["message"] for c in self.read(document_id)["checks"])

    def dashboard(self) -> dict:
        return self.http.get("/api/dashboard?from=2026-10&to=2026-12").json()


@pytest.fixture
def owner() -> Person:
    email = f"owner{next(_count)}@example.com"
    body = {"business": "Baraka", "kra_pin": PIN, "name": "Amani", "email": email, "password": PASSWORD}  # fmt: skip
    assert TestClient(app).post("/api/sign-up", json=body).status_code == 201
    return Person(email)


@pytest.fixture
def join():
    """Adds a colleague with a role to someone's business."""

    def add(owner: Person, role: str) -> Person:
        email = f"{role}{next(_count)}@example.com"
        response = owner.http.post(
            "/api/people", json={"name": role.title(), "email": email, "role": role}
        )
        token = response.json()["link"].rsplit("/", 1)[1]
        body = {"token": token, "password": PASSWORD}
        assert TestClient(app).post("/api/choose-password", json=body).status_code == 200
        return Person(email)

    return add


@pytest.fixture
def membership_id():
    def find(person: Person) -> str:
        with new_session() as session:
            return session.query(Membership).join(User).filter(User.email == person.email).one().id

    return find


@pytest.fixture
def folder(tmp_path) -> Path:
    return tmp_path
