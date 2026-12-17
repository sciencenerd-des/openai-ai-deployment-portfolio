"""Private history regressions; only synthetic reports and local temporary DBs."""

import os
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.audit_history import AuditHistory, Summary, history_lifespan, install_history, load_history
from app.pilot_access import Credential, PilotConfig, install_pilot_access

ORIGIN = "https://history-pilot.test"
WEB = Path(__file__).resolve().parent.parent / "web"
PASSWORD = "synthetic fixture only; not an actual password"
EXAMPLE = {
    "mode": "mock", "document_type": "tax_invoice", "currency": "INR",
    "subtotal": 1000, "total_tax": 180, "total": 1180,
    "findings": [{"code": "gstin_invalid", "severity": "warning"}],
}


@pytest.fixture(scope="module")
def credentials():
    return {user: Credential.for_password(PASSWORD) for user in ("test-alice", "test-bob")}


@pytest.fixture
def store(tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    return AuditHistory(private / "history.sqlite3", retention_days=7)


def app_for(store, users, *, pilot=True):
    app = FastAPI(lifespan=history_lifespan(store) if store else None)
    config = PilotConfig(ORIGIN, users) if pilot else None
    install_pilot_access(app, WEB, config)
    install_history(app, store)
    return app


def login(client, user):
    response = client.post(
        "/signin", data={"username": user, "password": PASSWORD}, headers={"Origin": ORIGIN},
        follow_redirects=False,
    )
    assert response.status_code == 303


def save(client, summary=EXAMPLE):
    return client.post("/api/history", json=summary, headers={"Origin": ORIGIN})


def test_disabled_by_default_and_rejects_storage_without_auth(monkeypatch, credentials, store):
    monkeypatch.delenv("BDI_HISTORY_DB", raising=False)
    assert load_history(pilot_enabled=False) is None
    with TestClient(app_for(None, credentials, pilot=False), base_url=ORIGIN) as client:
        assert client.get("/api/history").status_code == 404
    monkeypatch.setenv("BDI_HISTORY_DB", str(store.path))
    with pytest.raises(RuntimeError, match="requires private pilot"):
        load_history(pilot_enabled=False)
    monkeypatch.setenv("BDI_HISTORY_RETENTION_DAYS", "31")
    with pytest.raises(RuntimeError, match="between 1 and 30"):
        load_history(pilot_enabled=True)
    assert not store.path.exists()


def test_save_is_explicit_and_private_two_identities(store, credentials):
    app = app_for(store, credentials)
    with TestClient(app, base_url=ORIGIN) as alice:
        assert alice.get("/api/history").status_code == 401
        assert save(alice).status_code == 401
        login(alice, "test-alice")
        assert alice.get("/api/history").json() == []
        record = save(alice)
        assert record.status_code == 201
        payload = record.json()
        assert payload["summary"] == EXAMPLE
        assert payload["expires_at"] - payload["saved_at"] == 7 * 86400
        assert record.headers["Cache-Control"] == "no-store"

        # A second client against the same running app signs in as a different user.
        bob = TestClient(app, base_url=ORIGIN)
        login(bob, "test-bob")
        assert bob.get("/api/history").json() == []
        assert bob.delete("/api/history/" + payload["id"], headers={"Origin": ORIGIN}).status_code == 404
        assert len(alice.get("/api/history").json()) == 1
        assert alice.delete("/api/history/" + payload["id"]).status_code == 403
        assert alice.delete("/api/history/" + payload["id"], headers={"Origin": ORIGIN}).status_code == 204
        assert alice.get("/api/history").json() == []


def test_rejects_raw_extraction_and_caller_chosen_owner_without_echo(store, credentials):
    app = app_for(store, credentials)
    with TestClient(app, base_url=ORIGIN) as client:
        login(client, "test-alice")
        sentinel = "SYNTHETIC-PRIVATE-TEXT-SENTINEL"
        for attempted in (
            {**EXAMPLE, "owner": "test-bob"},
            {**EXAMPLE, "image_b64": sentinel},
            {**EXAMPLE, "invoice_number": sentinel},
            {**EXAMPLE, "raw_ocr": sentinel},
            {**EXAMPLE, "findings": [{"code": "gstin_invalid", "severity": "warning", "message": sentinel}]},
            {**EXAMPLE, "findings": [{"code": sentinel, "severity": "warning"}]},
        ):
            response = save(client, attempted)
            assert response.status_code == 422
            assert sentinel not in response.text
        large = client.post("/api/history", content=b" " * 8193, headers={"Origin": ORIGIN})
        assert large.status_code == 413
        assert client.get("/api/history").json() == []
        assert sentinel.encode() not in store.path.read_bytes()


def test_persists_across_restart_but_new_credential_cannot_inherit_workspace(store, credentials):
    with TestClient(app_for(store, credentials), base_url=ORIGIN) as first:
        login(first, "test-alice")
        original = save(first).json()
    reopened = AuditHistory(store.path, retention_days=7)
    with TestClient(app_for(reopened, credentials), base_url=ORIGIN) as second:
        login(second, "test-alice")
        assert second.get("/api/history").json() == [original]
    reissued = {**credentials, "test-alice": Credential.for_password(PASSWORD)}
    with TestClient(app_for(reopened, reissued), base_url=ORIGIN) as third:
        login(third, "test-alice")
        assert third.get("/api/history").json() == []


def test_expiry_hides_then_purges_rows_and_can_only_shorten_ttl(store):
    now = 100_000
    history = AuditHistory(store.path, retention_days=7, clock=lambda: now)
    history.initialize()
    report = history.save("owner", Summary.model_validate(EXAMPLE))
    shorter = AuditHistory(store.path, retention_days=1, clock=lambda: now)
    shorter.initialize()
    assert shorter.list("owner")[0].expires_at == report.saved_at + 86_400
    now += 86_400
    assert shorter.list("owner") == []
    assert not shorter.delete("owner", report.id)
    shorter.purge()
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT COUNT(*) FROM audit_summaries").fetchone() == (0,)


def test_database_refuses_unsafe_permissions_links_and_shared_parent(store):
    os.chmod(store.path.parent, 0o755)
    with pytest.raises(RuntimeError, match="private DB path"):
        store.initialize()
    os.chmod(store.path.parent, 0o700)
    store.initialize()
    assert store.path.stat().st_mode & 0o777 == 0o600
    os.chmod(store.path, 0o644)
    with pytest.raises(RuntimeError, match="private DB path"):
        store.initialize()
    os.chmod(store.path, 0o600)
    symlink = store.path.with_name("symlink.sqlite3")
    symlink.symlink_to(store.path)
    with pytest.raises(RuntimeError, match="private DB path"):
        AuditHistory(symlink, 7).initialize()
    hardlink = store.path.with_name("hardlink.sqlite3")
    os.link(store.path, hardlink)
    with pytest.raises(RuntimeError, match="private DB path"):
        store.initialize()


def test_capacity_limit_preserves_saved_records(monkeypatch, store, credentials):
    monkeypatch.setattr("app.audit_history.MAX_PER_IDENTITY", 1)
    app = app_for(store, credentials)
    with TestClient(app, base_url=ORIGIN) as client:
        login(client, "test-alice")
        record = save(client)
        assert record.status_code == 201
        assert save(client).status_code == 409
        assert client.get("/api/history").json() == [record.json()]
