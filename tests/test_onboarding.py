"""Workspaces made by Nexus HK, invitations and password resets."""

from datetime import timedelta

import pytest
from conftest import PASSWORD, Person, sample
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import mailer, prepare
from app.admin import make_admin
from app.config import get_settings
from app.db import new_session
from app.main import app
from app.models import AccountLink, Admin, User, now

NEW = "a-new-long-password"
_count = iter(range(1, 10**6))


def address(name: str) -> str:
    return f"{name}{next(_count)}@baraka.co.ke"


def choose(link: str, password=PASSWORD):
    token = link.rsplit("/", 1)[1]
    body = {"token": token, "password": password}
    return TestClient(app).post("/api/choose-password", json=body)


def sign_in(email: str, password=PASSWORD) -> int:
    body = {"email": email, "password": password}
    return TestClient(app).post("/api/sign-in", json=body).status_code


def user_id(email: str) -> str:
    with new_session() as session:
        return session.scalar(select(User.id).where(User.email == email))


@pytest.fixture
def admin() -> Person:
    email = address("admin")
    with new_session() as session:
        assert make_admin(session, email, PASSWORD)
        assert not make_admin(session, email, "ignored-the-second-time")
    return Person(email)


@pytest.fixture
def company(admin):
    """A workspace whose owner has joined."""

    def make(email=None):
        email = email or address("owner")
        body = {"company": "Mama Mboga Ltd", "name": "Wanjiru", "email": email}
        reply = admin.http.post("/api/admin/companies", json=body)
        assert reply.status_code == 201, reply.text
        if "link" in reply.json():
            assert choose(reply.json()["link"]).status_code == 200
        person = Person(email)
        listed = admin.http.get("/admin").text
        person.business_id = listed.split("/api/admin/companies/")[1].split("/")[0]
        return person

    return make


@pytest.fixture
def outbox(monkeypatch):
    messages = []
    for name, value in {
        "smtp_user": "hello@nexus.co.ke",
        "smtp_password": "secret",
        "site_url": "https://app.nexus.co.ke",
    }.items():
        monkeypatch.setattr(get_settings(), name, value)
    monkeypatch.setattr(mailer, "send", messages.append)
    return messages


def link_in(message) -> str:
    text = message.get_body(("plain",)).get_content()
    return next(line for line in text.splitlines() if "/choose-password/" in line)


ADMIN_CALLS = [
    ("GET", "/admin"),
    ("POST", "/api/admin/companies"),
    ("POST", "/api/admin/companies/x/pause"),
    ("POST", "/api/admin/companies/x/reopen"),
    ("POST", "/api/admin/companies/x/owners/y/link"),
    ("DELETE", "/api/admin/demo-requests/1"),
]


@pytest.mark.parametrize(("method", "path"), ADMIN_CALLS)
def test_only_admins_can_manage_companies(owner, method, path):
    body = {"company": "X", "name": "X", "email": "x@baraka.co.ke"}
    assert owner.http.request(method, path, json=body).status_code == 403
    visitor = TestClient(app, follow_redirects=False).request(method, path, json=body)
    assert visitor.status_code in (401, 303)


def test_an_admin_without_a_company_lands_on_the_admin_page(admin):
    assert "Create a company" in admin.http.get("/").text
    assert admin.http.get("/api/documents").status_code == 401


def test_an_admin_cannot_open_a_companys_documents(admin, company):
    [document] = company().upload(sample())
    assert admin.http.get(f"/api/documents/{document}").status_code == 401


def test_a_new_company_is_private_and_its_owner_joins_by_link(admin, owner):
    email = address("owner")
    body = {"company": "Mama Mboga Ltd", "name": "Wanjiru", "email": email}
    link = admin.http.post("/api/admin/companies", json=body).json()["link"]
    assert sign_in(email, "") == 401
    assert "hasn’t joined yet" in admin.http.get("/admin").text
    path = link.split("localhost:8000")[1]
    assert "Karibu, Wanjiru" in TestClient(app).get(path).text
    assert choose(link, "short").status_code == 422
    assert choose(link).status_code == 200
    assert choose(link, NEW).status_code == 410
    assert "no longer works" in TestClient(app).get(path).text
    [document] = owner.upload(sample())
    newcomer = Person(email)
    assert "Mama Mboga Ltd" in newcomer.http.get("/").text
    assert newcomer.http.get(f"/api/documents/{document}").status_code == 404


def test_pausing_shuts_everyone_out_until_it_is_reopened(admin, company, owner):
    person = company()
    path = f"/api/admin/companies/{person.business_id}"
    assert admin.http.post(f"{path}/pause").status_code == 200
    assert person.http.get("/api/documents").status_code == 401
    refused = TestClient(app).post(
        "/api/sign-in", json={"email": person.email, "password": PASSWORD}
    )
    assert refused.status_code == 403 and "paused" in refused.json()["detail"]
    assert owner.http.get("/api/documents").status_code == 200
    assert admin.http.post(f"{path}/reopen").status_code == 200
    assert person.http.get("/api/documents").status_code == 200


def test_someone_in_two_companies_keeps_the_one_that_is_open(admin, company, owner):
    person = company()
    first = person.business_id
    company(person.email)
    assert person.http.post(f"/api/switch/{first}").status_code == 200
    admin.http.post(f"/api/admin/companies/{first}/pause")
    assert person.http.get("/api/documents").status_code == 200
    assert person.http.post(f"/api/switch/{first}").status_code == 404


def test_a_paused_company_gets_no_report_emails(admin, outbox):
    person = company_by_email(admin, outbox)
    person.upload(sample())
    person.http.patch("/api/reports/schedule", json={"spending_email": True})
    admin.http.post(f"/api/admin/companies/{person.business_id}/pause")
    outbox.clear()
    with new_session() as session:
        mailer.send_due(session)
    assert [m for m in outbox if m["To"] == person.email] == []
    admin.http.post(f"/api/admin/companies/{person.business_id}/reopen")
    with new_session() as session:
        mailer.send_due(session)
    assert len([m for m in outbox if m["To"] == person.email]) == 1


def company_by_email(admin, outbox) -> Person:
    email = address("owner")
    body = {"company": "Duka Ltd", "name": "Otieno", "email": email}
    reply = admin.http.post("/api/admin/companies", json=body).json()
    assert "link" not in reply
    message = outbox[-1]
    assert message["To"] == email and message["Subject"] == "Join Duka Ltd on Nexus HK"
    assert link_in(message).startswith("https://app.nexus.co.ke/")
    assert choose(link_in(message)).status_code == 200
    person = Person(email)
    listed = admin.http.get("/admin").text
    person.business_id = listed.split("/api/admin/companies/")[1].split("/")[0]
    return person


def test_a_reset_is_emailed_once_and_signs_out_other_devices(admin, outbox):
    person = company_by_email(admin, outbox)
    outbox.clear()
    with new_session() as session:
        session.execute(update(AccountLink).values(created_at=now() - timedelta(hours=1)))
        session.commit()
    visitor = TestClient(app)
    for email in (person.email.upper(), person.email, "nobody@baraka.co.ke"):
        reply = visitor.post("/api/forgot-password", json={"email": email})
        assert (reply.status_code, reply.json()) == (200, {"ok": True})
    [message] = outbox
    assert choose(link_in(message), NEW).status_code == 200
    assert person.http.get("/api/documents").status_code == 401
    assert (sign_in(person.email), sign_in(person.email, NEW)) == (401, 200)


def test_links_run_out(owner):
    email = address("staff")
    reply = owner.http.post("/api/people", json={"name": "Juma", "email": email, "role": "staff"})
    with new_session() as session:
        session.execute(
            update(AccountLink)
            .where(AccountLink.user_id == user_id(email))
            .values(expires_at=now() - timedelta(seconds=1))
        )
        session.commit()
    assert choose(reply.json()["link"]).status_code == 410


def test_a_new_invitation_replaces_the_old_one_until_they_join(owner, membership_id):
    email = address("staff")
    old = owner.http.post("/api/people", json={"name": "Juma", "email": email, "role": "staff"})
    listed = owner.http.get("/settings").text
    path = listed.split('data-link="')[1].split('"')[0]
    new = owner.http.post(path).json()["link"]
    assert choose(old.json()["link"]).status_code == 410
    assert choose(new).status_code == 200
    # Someone who has joined may belong to other companies, so an owner can't reset them.
    assert owner.http.post(path).status_code == 409


def test_one_companys_unused_link_cannot_open_another_company(owner, admin):
    email = address("accountant")
    body = {"name": "Zawadi", "email": email, "role": "accountant"}
    link = owner.http.post("/api/people", json=body).json()["link"]
    other = {"company": "Rival Ltd", "name": "Zawadi", "email": email}
    assert admin.http.post("/api/admin/companies", json=other).status_code == 409
    assert choose(link).status_code == 200
    assert admin.http.post("/api/admin/companies", json=other).status_code == 201


def test_an_admin_can_help_an_owner_who_is_locked_out(admin, company):
    person = company()
    path = f"/api/admin/companies/{person.business_id}/owners/{user_id(person.email)}/link"
    assert choose(admin.http.post(path).json()["link"], NEW).status_code == 200
    assert sign_in(person.email, NEW) == 200


def test_making_an_admin_replaces_a_password_someone_else_chose(owner):
    with new_session() as session:
        assert make_admin(session, owner.email, NEW)
    assert owner.http.get("/api/documents").status_code == 401
    assert (sign_in(owner.email), sign_in(owner.email, NEW)) == (401, 200)


def test_a_deployment_makes_the_admin(monkeypatch, capsys):
    email = address("boss")
    monkeypatch.setattr(get_settings(), "admin_email", email)
    monkeypatch.setattr(get_settings(), "admin_password", "short")
    with pytest.raises(SystemExit, match="ADMIN_PASSWORD"):
        prepare.add_admin(get_settings())
    monkeypatch.setattr(get_settings(), "admin_password", PASSWORD)
    prepare.main()
    with new_session() as session:
        assert session.get(Admin, user_id(email))


def test_demo_requests_fill_in_the_form_and_can_be_deleted(admin):
    email = address("lead")
    body = {"name": "Akinyi", "company": "Akinyi & Sons", "email": email}
    assert TestClient(app).post("/api/demo-requests", json=body).is_success
    listed = admin.http.get("/admin").text
    number = listed.split("/admin?request=")[1].split("#")[0]
    assert f'value="{email}"' in admin.http.get(f"/admin?request={number}").text
    assert admin.http.delete(f"/api/admin/demo-requests/{number}").status_code == 200
    assert email not in admin.http.get("/admin").text
