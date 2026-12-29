import pytest
from conftest import PASSWORD, Person, sample
from fastapi.testclient import TestClient

from app.main import app

EVERYONE = ["staff", "bookkeeper", "owner", "accountant"]
# What the permissions table in the specification allows, tried directly on the API.
CALLS = {
    "upload": ({"staff", "bookkeeper", "owner"}, "POST", "/api/documents", None),
    "correct": ({"bookkeeper", "owner"}, "PATCH", "/api/documents/{id}", {"number": "N1"}),
    "approve": ({"bookkeeper", "owner"}, "POST", "/api/documents/{id}/approve", {"accept_warnings": True}),
    "reopen": ({"bookkeeper", "owner"}, "POST", "/api/documents/{id}/reopen", None),
    "kra": ({"bookkeeper", "owner"}, "POST", "/api/documents/{id}/kra-check", {"result": "valid"}),
    "dashboard": ({"bookkeeper", "owner", "accountant"}, "GET", "/api/dashboard", None),
    "export": ({"bookkeeper", "owner", "accountant"}, "POST", "/api/export", None),
    "delete": ({"owner"}, "DELETE", "/api/documents/{id}", None),
    "settings": ({"owner"}, "PATCH", "/api/business", {"name": "New name"}),
    "add person": ({"owner"}, "POST", "/api/people", {"name": "X", "email": "x@example.com", "role": "staff"}),
}  # fmt: skip


@pytest.mark.parametrize("action", CALLS)
def test_each_role_can_do_only_what_the_table_allows(owner, join, action):
    allowed, method, path, body = CALLS[action]
    [document] = owner.upload(sample())
    for role in EVERYONE:
        person = owner if role == "owner" else join(owner, role)
        if role in allowed:
            continue
        response = person.http.request(method, path.format(id=document), json=body)
        assert response.status_code == 403, f"{role} should not be able to {action}"
    data = owner.read(document)
    assert (data["status"], data["number"]) == ("needs_review", "INV-1")


@pytest.mark.parametrize("role", ["bookkeeper", "accountant"])
def test_allowed_calls_work(owner, join, role):
    [document] = owner.upload(sample())
    person = join(owner, role)
    assert person.http.get("/api/dashboard").status_code == 200
    if role == "bookkeeper":
        assert person.approve(document).status_code == 200
        assert person.http.post("/api/export?from=2026-11&to=2026-11").status_code == 200


def test_staff_see_only_their_own_uploads(owner, join):
    staff = join(owner, "staff")
    [theirs] = owner.upload(sample())
    [own] = staff.upload(sample("INV-2"))
    listed = [d["id"] for d in staff.http.get("/api/documents").json()["documents"]]
    assert listed == [own]
    assert staff.http.get(f"/api/documents/{theirs}").status_code == 404
    assert staff.http.get(f"/api/documents/{theirs}/pages/1").status_code == 404
    assert "INV-1" not in staff.http.get("/documents").text


def test_another_business_cannot_reach_a_document(owner):
    [document] = owner.upload(sample())
    body = {"business": "Rival", "name": "R", "email": "rival@example.com", "password": PASSWORD}
    TestClient(app).post("/api/sign-up", json=body)
    rival = Person("rival@example.com")
    for path in ("", "/original", "/pages/1", "/history"):
        assert rival.http.get(f"/api/documents/{document}{path}").status_code == 404
    assert rival.http.get(f"/documents/{document}").status_code == 404
    assert rival.correct(document, number="X").status_code == 404
    assert rival.approve(document).status_code == 404
    assert rival.http.delete(f"/api/documents/{document}").status_code == 404
    assert rival.http.get(f"/api/documents?ids={document}").json()["documents"] == []
    [own] = rival.upload(sample("CN-5", doc_type="credit_note", original_number="INV-1"))
    assert rival.correct(own, original_id=document).status_code == 422


def test_signed_out_visitors_get_nothing(owner):
    [document] = owner.upload(sample())
    visitor = TestClient(app, follow_redirects=False)
    assert visitor.get(f"/api/documents/{document}").status_code == 401
    assert visitor.get("/documents").headers["location"] == "/sign-in"


def test_removed_people_lose_access_at_once(owner, join, membership_id):
    staff = join(owner, "staff")
    assert staff.http.get("/api/documents").status_code == 200
    assert owner.http.delete(f"/api/people/{membership_id(staff)}").status_code == 200
    assert staff.http.get("/api/documents").status_code == 401


def test_a_business_always_keeps_one_owner(owner, join, membership_id):
    mine = membership_id(owner)
    assert owner.http.delete(f"/api/people/{mine}").status_code == 409
    assert owner.http.patch(f"/api/people/{mine}", json={"role": "staff"}).status_code == 409
    join(owner, "owner")
    assert owner.http.patch(f"/api/people/{mine}", json={"role": "staff"}).status_code == 200


def test_role_changes_are_in_the_history(owner, join, membership_id):
    staff = join(owner, "staff")
    owner.http.patch(f"/api/people/{membership_id(staff)}", json={"role": "bookkeeper"})
    assert "Role changed" in owner.http.get("/settings").text


def test_separate_approver(owner, join):
    owner.http.patch("/api/business", json={"separate_approver": True})
    [document] = owner.upload(sample())
    assert owner.approve(document).status_code == 403
    assert join(owner, "bookkeeper").approve(document).status_code == 200


def test_requests_from_another_site_are_refused(owner):
    headers = {"Origin": "https://evil.example"}
    assert owner.http.post("/api/sign-out", headers=headers).status_code == 403
    assert owner.http.get("/api/documents").status_code == 200


def test_repeated_wrong_passwords_are_slowed_down(owner):
    visitor = TestClient(app)
    body = {"email": owner.email, "password": "wrong"}
    codes = [visitor.post("/api/sign-in", json=body).status_code for _ in range(9)]
    assert codes == [401] * 8 + [429]


def test_changing_the_password_signs_out_other_devices(owner):
    other = Person(owner.email)
    body = {"current": PASSWORD, "new": "another-long-password"}
    assert owner.http.post("/api/password", json=body).status_code == 200
    assert owner.http.get("/api/documents").status_code == 200
    assert other.http.get("/api/documents").status_code == 401


@pytest.mark.parametrize("path", ["/", "/documents", "/upload", "/suppliers", "/settings"])
def test_pages_open(owner, path):
    owner.upload(sample(supplier_name="Fish <b>& Chips</b>"))
    response = owner.http.get(path)
    assert response.status_code == 200
    assert "<b>& Chips" not in response.text
