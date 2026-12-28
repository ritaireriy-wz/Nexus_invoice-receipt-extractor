"""A hosted copy: files in the database, no background worker, and safer defaults."""

from datetime import timedelta

import pytest
from conftest import sample
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import worker
from app.config import Settings, get_settings
from app.db import new_session
from app.main import create_app
from app.models import Document, StoredFile, now
from app.prepare import missing_password
from samples.generate import draw_pdf


@pytest.fixture
def hosted(monkeypatch):
    monkeypatch.setattr(get_settings(), "hosted", True)
    monkeypatch.setattr(get_settings(), "file_store", "database")


def stored(document_id: str) -> int:
    with new_session() as session:
        query = select(func.count()).where(StoredFile.document_id == document_id)
        return session.scalar(query)


def test_vercel_changes_the_defaults(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("ALLOW_SIGNUP", "true")
    monkeypatch.delenv("RUN_WORKER")
    settings = Settings(_env_file=None)
    assert (settings.file_store, settings.run_worker, settings.max_upload_mb) == (
        "database",
        False,
        4,
    )
    assert settings.secure_cookies
    assert settings.allow_signup, "a choice made by the owner is kept"


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg"])
def test_database_addresses_from_hosts_work(scheme):
    settings = Settings(_env_file=None, database_url=f"{scheme}://u:p@host/db?sslmode=require")
    assert settings.db_url == "postgresql+psycopg://u:p@host/db?sslmode=require"


def test_upload_is_read_before_the_reply(hosted, owner):
    item = sample("H-1")
    [document_id] = owner.upload(item, read=False)
    assert owner.read(document_id)["status"] == "needs_review"
    assert stored(document_id) == 2
    original = owner.http.get(f"/api/documents/{document_id}/original")
    assert original.content[:5] == b"%PDF-"
    assert "H-1.pdf" in original.headers["content-disposition"]
    page = owner.http.get(f"/api/documents/{document_id}/pages/1")
    assert page.content[:2] == b"\xff\xd8"


def test_original_downloads_unchanged(hosted, owner):
    data = draw_pdf(sample("H-2"))
    files = [("files", ("a file, août.pdf", data, "application/pdf"))]
    document_id = owner.http.post("/api/documents", files=files).json()["files"][0]["id"]
    assert owner.http.get(f"/api/documents/{document_id}/original").content == data


def test_deleting_a_document_deletes_its_files(hosted, owner):
    [document_id] = owner.upload(sample("H-3"), read=False)
    assert owner.http.delete(f"/api/documents/{document_id}").status_code == 200
    assert stored(document_id) == 0


def test_only_abandoned_documents_go_back_in_the_queue(hosted, owner):
    old, fresh = owner.upload(sample("H-4"), sample("H-5"), read=False)
    with new_session() as session:
        for document_id, age in ((old, 60), (fresh, 1)):
            document = session.get(Document, document_id)
            document.status = "processing"
            document.created_at = now() - timedelta(minutes=age)
        session.commit()
    worker.read_now()
    assert owner.read(old)["status"] == "needs_review"
    assert owner.read(fresh)["status"] == "processing"


def test_without_a_database_the_site_says_how_to_add_one(monkeypatch):
    monkeypatch.setattr(get_settings(), "hosted", True)
    monkeypatch.setattr(get_settings(), "database_url", "")
    response = TestClient(create_app()).get("/sign-in")
    assert response.status_code == 503
    assert "Connect a database" in response.text


def test_a_missing_password_names_the_environment(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "preview")
    monkeypatch.delenv("DEMO_PASSWORD", raising=False)
    assert "isn't set for Preview" in missing_password()
    monkeypatch.setenv("DEMO_PASSWORD", "")
    assert "is empty for Preview" in missing_password()
