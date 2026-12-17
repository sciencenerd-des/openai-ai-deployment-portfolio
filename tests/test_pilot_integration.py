"""Smoke-test real application routes with signed-in synthetic accounts."""
import os
import subprocess
import sys

def test_private_mock_pilot_exports_and_isolates_history(tmp_path):
    env = dict(os.environ, USE_MOCK="1", BDI_PILOT_AUTH="1",
               BDI_PILOT_ORIGIN="https://integrated-pilot.test")
    for key in ("OPENAI_API_KEY", "BDI_QA_OPENAI_API_KEY"):
        env.pop(key, None)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    env["BDI_HISTORY_DB"] = str(private / "audit.sqlite3")
    script = """
import json
import os
from io import BytesIO
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from app.pilot_access import Credential

password = "synthetic test fixture, not a real password"
users = {user: Credential.for_password(password) for user in ("test-a", "test-b")}
os.environ["BDI_PILOT_USERS_JSON"] = json.dumps({
    user: c.salt.hex() + ":" + c.digest.hex() for user, c in users.items()
})
from app.main import app

origin = os.environ["BDI_PILOT_ORIGIN"]
headers = {"Origin": origin}

def sign_in(client, user):
    r = client.post("/signin", data={"username": user, "password": password},
                    headers=headers, follow_redirects=False)
    assert r.status_code == 303 and "Secure" in r.headers["set-cookie"]

def workbook(client, route, report, sheet):
    r = client.post(route, json=report, headers=headers)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert sheet in load_workbook(BytesIO(r.content), read_only=True).sheetnames

with TestClient(app, base_url=origin) as first:
    assert first.get("/api/health").json()["mode"] == "mock"
    assert first.get("/", follow_redirects=False).headers["location"] == "/signin"
    assert first.get("/privacy").status_code == 200
    for kind in ("invoice", "reconciliation"):
        assert first.post("/api/export/" + kind, json={}, headers=headers).status_code == 401
    sign_in(first, "test-a")
    report = first.post("/api/analyze", data={"text": "sample"}, headers=headers).json()
    workbook(first, "/api/export/invoice", report, "Invoice summary")
    raw = first.get("/api/reconcile/sample").json()
    workbook(first, "/api/export/reconciliation?sample=true", raw, "Matches")
    assert first.get("/api/history").json() == []
    save = first.post("/api/history", json={
        "mode": report["mode"], "document_type": "tax_invoice", "currency": "INR",
        "subtotal": 1000, "total_tax": 180, "total": 1180, "findings": [],
    }, headers=headers)
    assert save.status_code == 201
    record = save.json()
    first.post("/signout", headers=headers, follow_redirects=False)
    assert first.post("/api/export/invoice", json=report, headers=headers).status_code == 401

with TestClient(app, base_url=origin) as after:
    sign_in(after, "test-b")
    assert after.get("/api/history").json() == []
    assert after.delete("/api/history/" + record["id"], headers=headers).status_code == 404
    sign_in(after, "test-a")
    assert after.get("/api/history").json() == [record]
    assert after.delete("/api/history/" + record["id"], headers=headers).status_code == 204
"""
    result = subprocess.run([sys.executable, "-c", script], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
