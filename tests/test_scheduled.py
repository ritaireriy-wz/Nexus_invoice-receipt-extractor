from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from conftest import sample
from fastapi.testclient import TestClient

from app import links, mailer, reports, scheduled
from app.config import get_settings
from app.main import app


@pytest.fixture(autouse=True)
def monday(monkeypatch):
    """Monday 16 November 2026, just after midnight in Nairobi and still Sunday in UTC."""
    monkeypatch.setattr(reports, "now", lambda: datetime(2026, 11, 15, 21, 30, tzinfo=UTC))


def report(person, name="spending", query=""):
    response = person.http.get(f"/api/reports/{name}?{query}")
    assert response.status_code == 200, response.text
    return response.json()


def due(person) -> dict:
    return {r["report"]: r for r in person.http.get("/api/reports").json()["reports"]}


@pytest.mark.parametrize(
    ("every", "first", "last"),
    [
        ("daily", date(2026, 11, 15), date(2026, 11, 15)),
        ("weekly", date(2026, 11, 9), date(2026, 11, 15)),
        ("monthly", date(2026, 10, 1), date(2026, 10, 31)),
    ],
)
def test_the_latest_period_is_the_last_one_that_ended(every, first, last):
    span = scheduled.latest(every)
    assert (span.first, span.last) == (first, last)


@pytest.mark.parametrize("every", ["daily", "weekly", "two_weeks", "monthly"])
def test_periods_follow_each_other_without_gaps(every):
    span = scheduled.span_of(every, date(2023, 12, 20))
    for _ in range(40):
        assert span.after.before == span
        assert (span.after.first - span.last).days == 1
        span = span.after
    if every == "two_weeks":
        assert (span.first.weekday(), (span.last - span.first).days) == (0, 13)


def test_owner_chooses_how_often(owner):
    owner.upload(sample())
    assert due(owner)["spending"]["every"] == "weekly"
    body = {"spending": "daily", "vat": "two_weeks", "waiting": "off"}
    assert owner.http.patch("/api/reports/schedule", json=body).status_code == 200
    reports_due = due(owner)
    assert reports_due["spending"]["last"] == "2026-11-15"
    assert reports_due["spending"]["next"] == "2026-11-17"
    assert reports_due["vat"]["every"] == "two_weeks"
    assert reports_due["missing"]["every"] == "weekly"
    assert "waiting" not in reports_due
    assert "Spending report" in owner.http.get("/settings").text
    bad = owner.http.patch("/api/reports/schedule", json={"spending": "hourly"})
    assert bad.status_code == 422


def test_only_the_owner_changes_the_schedule_and_staff_see_no_reports(owner, join):
    bookkeeper, staff = join(owner, "bookkeeper"), join(owner, "staff")
    assert bookkeeper.http.get("/reports").status_code == 200
    assert bookkeeper.http.patch("/api/reports/schedule", json={"vat": "off"}).status_code == 403
    for path in ("/api/reports", "/api/reports/spending", "/reports", "/reports/spending"):
        assert staff.http.get(path).status_code == 403


def test_spending_uses_approved_documents_less_credit_notes(owner):
    note = sample(
        "CN-1", 2500, doc_type="credit_note", original_number="INV-1", issue_date=date(2026, 11, 13)
    )
    earlier = sample("INV-0", 1000, issue_date=date(2026, 11, 8))
    ids = owner.upload(sample("INV-1"), note, earlier, sample("INV-2", 8000))
    owner.correct(ids[1], original_id=ids[0])
    for document in ids[:3]:
        assert owner.approve(document).status_code == 200
    data = report(owner)
    assert Decimal(data["headline"]["value"]) == Decimal("11600.00")
    assert data["compared"] == "KSh 10,440.00 more than the week before."
    days = {d["name"]: Decimal(d["total"]) for d in data["by_day"]}
    assert len(days) == 7
    assert (days["2026-11-12"], days["2026-11-13"]) == (14500, -2900)
    assert data["notes"] == ["1 document is waiting for approval and not counted yet."]
    [supplier] = data["lists"][0]["rows"]
    assert (Decimal(supplier["total"]), supplier["documents"]) == (11600, 2)
    # The month agrees with the dashboard.
    month = report(owner, query="every=monthly&on=2026-11-03")
    figures = owner.http.get("/api/dashboard?from=2026-11&to=2026-11").json()
    assert month["headline"]["value"] == figures["purchases"]
    assert (month["finished"], month["compared"]) == (False, None)
    day = report(owner, query="every=daily&on=2026-11-12")
    assert Decimal(day["headline"]["value"]) == 14500


def test_other_reports(owner):
    good, gap, _waiting = owner.upload(
        sample("INV-1"), sample("INV-2", 8000, buyer_pin=None), sample("INV-3", 500)
    )
    owner.approve(good)
    owner.approve(gap)
    missing = report(owner, "missing")
    assert Decimal(missing["headline"]["value"]) == 9280
    assert [d["number"] for d in missing["documents"]] == ["INV-2"]
    vat = report(owner, "vat", "every=weekly")
    assert Decimal(vat["headline"]["value"]) == 3280
    assert Decimal(vat["figures"][0]["value"]) == 1280
    # Uploads carry the real clock's date, so ask for a period that includes it.
    span = scheduled.Span("daily", date(2020, 1, 1), date(2099, 1, 1))
    with scheduled_session(owner) as (session, business):
        waiting = scheduled.build(session, business, "waiting", span)
    assert waiting["headline"]["value"] == 1
    assert [f["value"] for f in waiting["figures"][:2]] == [3, 2]


def scheduled_session(person):
    from contextlib import contextmanager

    from app.db import new_session
    from app.models import Business, Membership, User

    @contextmanager
    def opened():
        with new_session() as session:
            query = session.query(Business).join(Membership).join(User)
            yield session, query.filter(User.email == person.email).one()

    return opened()


def test_a_report_is_new_until_each_person_opens_it(owner, join, monkeypatch):
    owner.upload(sample())
    bookkeeper = join(owner, "bookkeeper")
    assert "4 new reports" in owner.http.get("/").text
    assert "report.js" in owner.http.get("/reports/spending").text
    assert owner.http.post("/api/reports/spending/seen").status_code == 200
    assert not due(owner)["spending"]["new"]
    assert due(bookkeeper)["spending"]["new"]
    assert "3 new reports" in owner.http.get("/").text
    monkeypatch.setattr(reports, "now", lambda: datetime(2026, 11, 23, 5, tzinfo=UTC))
    assert due(owner)["spending"]["new"]


def test_reports_stay_inside_one_business(owner):
    from conftest import PASSWORD, Person

    owner.approve(owner.upload(sample())[0])
    body = {
        "business": "Rival",
        "name": "R",
        "email": "rival-reports@example.com",
        "password": PASSWORD,
    }
    assert TestClient(app).post("/api/sign-up", json=body).status_code == 201
    rival = Person("rival-reports@example.com")
    assert report(rival)["count"] == 0
    assert due(rival) == {}


@pytest.mark.parametrize("name", ["spending", "missing", "vat", "waiting"])
@pytest.mark.parametrize("every", ["daily", "weekly", "two_weeks", "monthly"])
def test_every_report_page_opens(owner, name, every):
    assert owner.http.get(f"/reports/{name}?every={every}").status_code == 200
    assert owner.http.get(f"/reports/{name}?every={every}&on=2026-11-16").status_code == 200


@pytest.fixture
def outbox(monkeypatch):
    """Email set up, with messages kept in a list instead of being sent."""
    messages = []
    for name, value in {
        "smtp_user": "reports@nexus.co.ke",
        "smtp_password": "secret",
        "cron_secret": "a-long-cron-secret",
        "site_url": "https://app.nexus.co.ke",
    }.items():
        monkeypatch.setattr(get_settings(), name, value)
    monkeypatch.setattr(mailer, "UNREAL", ())
    # Invitations are tested on their own, so hand their links over instead.
    monkeypatch.setattr(links, "can_email", lambda _user: False)
    monkeypatch.setattr(mailer, "send", messages.append)
    return messages


def run_cron(secret="a-long-cron-secret"):
    headers = {"Authorization": f"Bearer {secret}"}
    return TestClient(app).get("/api/cron/reports", headers=headers)


def to(messages, person):
    return [m for m in messages if m["To"] == person.email]


def test_only_chosen_reports_are_emailed_once_and_only_to_owners(owner, join, outbox, monkeypatch):
    join(owner, "bookkeeper")
    owner.approve(owner.upload(sample())[0])
    run_cron()
    assert to(outbox, owner) == []
    owner.http.patch("/api/reports/schedule", json={"spending_email": True, "vat_email": False})
    assert run_cron().status_code == 200
    assert run_cron().json()["sent"] == 0
    [message] = to(outbox, owner)
    assert len(outbox) == 1
    assert message["Subject"] == "Baraka: Spending, 9 to 15 Nov 2026"
    for part in ("plain", "html"):
        text = message.get_body((part,)).get_content()
        assert "KSh 14,500.00" in text
        assert "https://app.nexus.co.ke/reports/spending?every=weekly" in text
        assert "VAT on purchases" not in text
    monkeypatch.setattr(reports, "now", lambda: datetime(2026, 11, 23, 5, tzinfo=UTC))
    run_cron()
    assert len(to(outbox, owner)) == 2


def test_an_email_that_failed_is_tried_again(owner, outbox, monkeypatch):
    owner.upload(sample())
    owner.http.patch("/api/reports/schedule", json={"spending_email": True, "waiting_email": True})

    def refuse(_message):
        raise OSError("no connection")

    with monkeypatch.context() as broken:
        broken.setattr(mailer, "send", refuse)
        assert run_cron().status_code == 502
    assert run_cron().status_code == 200
    [message] = to(outbox, owner)
    assert message["Subject"] == "Baraka: 2 reports: Spending, Documents waiting"


def test_emails_need_the_secret_and_a_real_address(owner, outbox, monkeypatch):
    owner.upload(sample())
    owner.http.patch("/api/reports/schedule", json={"spending_email": True})
    assert run_cron("wrong").status_code == 401
    monkeypatch.setattr(mailer, "UNREAL", ("example.com",))
    assert run_cron().json() == {"sent": 0, "failed": 0}
    monkeypatch.setattr(get_settings(), "cron_secret", "")
    assert run_cron("").status_code == 401
    assert outbox == []


def test_supplier_names_cannot_add_html_to_an_email(owner, outbox):
    [document] = owner.upload(sample())
    owner.correct(document, supplier_name="<img src=x>")
    owner.approve(document)
    owner.http.patch("/api/reports/schedule", json={"spending_email": True})
    run_cron()
    [message] = to(outbox, owner)
    assert "<img" not in message.get_body(("html",)).get_content()
