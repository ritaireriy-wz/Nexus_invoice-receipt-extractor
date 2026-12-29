import smtplib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import demo, mailer
from app.config import get_settings
from app.db import new_session
from app.main import app
from app.models import DemoRequest

ASK = {"name": "Wanjiru", "company": "Baraka", "email": "Wanjiru@Baraka.test", "invoices": "Under 50"}  # fmt: skip


@pytest.fixture
def visitor():
    with new_session() as session:
        session.execute(delete(DemoRequest))
        session.commit()
    return TestClient(app)


def saved() -> list[DemoRequest]:
    with new_session() as session:
        return list(session.scalars(select(DemoRequest)))


def test_visitors_see_the_landing_page_and_members_the_dashboard(owner, visitor):
    page = visitor.get("/")
    assert page.status_code == 200
    assert "Nexus Hakiki" in page.text and "/sign-up" not in page.text
    assert "Nexus Hakiki" not in owner.http.get("/").text


def test_a_demo_request_is_saved_and_a_correction_replaces_it(visitor):
    assert visitor.post("/api/demo-requests", json=ASK).status_code == 201
    assert visitor.post("/api/demo-requests", json=ASK | {"phone": "0700 000 000"}).is_success
    [request] = saved()
    assert (request.email, request.phone) == ("wanjiru@baraka.test", "0700 000 000")
    assert "Baraka" in demo.describe(request)


@pytest.mark.parametrize("change", [{"email": "nobody"}, {"name": "  "}, {"invoices": "lots"}])
def test_an_unusable_request_is_refused(visitor, change):
    assert visitor.post("/api/demo-requests", json=ASK | change).status_code == 422
    assert saved() == []


def test_scripts_and_floods_are_not_kept(visitor, monkeypatch):
    assert visitor.post("/api/demo-requests", json=ASK | {"website": "spam"}).is_success
    assert saved() == []
    monkeypatch.setattr(demo, "DAILY_LIMIT", 1)
    assert visitor.post("/api/demo-requests", json=ASK).is_success
    other = ASK | {"email": "other@baraka.test"}
    assert visitor.post("/api/demo-requests", json=other).status_code == 429


def test_a_request_is_emailed_once_and_kept_if_the_email_fails(visitor, monkeypatch):
    sent = []
    monkeypatch.setattr(get_settings(), "smtp_user", "hello@nexus.test")
    monkeypatch.setattr(get_settings(), "smtp_password", "secret")
    monkeypatch.setattr(mailer, "send", sent.append)
    company = {"company": "Baraka\nBcc: someone@else.test"}
    for _ in range(2):
        assert visitor.post("/api/demo-requests", json=ASK | company).is_success
    [message] = sent
    assert message["To"] == "hello@nexus.test" and message["Bcc"] is None

    def refuse(_message):
        raise smtplib.SMTPException("refused")

    monkeypatch.setattr(mailer, "send", refuse)
    assert visitor.post("/api/demo-requests", json=ASK | {"email": "b@baraka.test"}).is_success
    assert len(saved()) == 2
