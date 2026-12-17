"""Run with synthetic accounts, no network or model keys."""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.pilot_access import (
    COOKIE_NAME, IDLE_TTL, SESSION_TTL, Credential, PilotConfig, Sessions,
    install_pilot_access, load_pilot_config,
)

WEB = Path(__file__).resolve().parent.parent / "web"
ORIGIN = "https://pilot.test"
USER = "synthetic-tester"
PASSWORD = "demo test passphrase, not a real account"


@pytest.fixture(scope="module")
def credential():
    return Credential.for_password(PASSWORD)


def demo_client(config):
    app = FastAPI()
    install_pilot_access(app, WEB, config)

    @app.get("/")
    def home():
        return {"workbench": True}

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.post("/api/analyze")
    def analysis():
        return {"mode": "mock"}

    @app.get("/api/new-route")
    def future_api():
        return {"protected": True}

    return TestClient(app, base_url=ORIGIN)


@pytest.fixture
def client(credential):
    return demo_client(PilotConfig(ORIGIN, {USER: credential}))


def sign_in(client, username=USER, password=PASSWORD, origin=ORIGIN):
    headers = {"Origin": origin} if origin is not None else {}
    return client.post(
        "/signin", data={"username": username, "password": password},
        headers=headers, follow_redirects=False,
    )


def test_public_demo_is_unchanged_and_shows_notice():
    client = demo_client(None)
    assert client.get("/signin").status_code == 404
    assert client.get("/").json()["workbench"]
    assert client.post("/api/analyze").json()["mode"] == "mock"
    notice = client.get("/privacy")
    assert notice.status_code == 200
    assert "Public demo: use synthetic examples only" in notice.text
    assert "not zero data retention" in notice.text
    assert "frame-ancestors 'none'" in notice.headers["content-security-policy"]
    assert "set-cookie" not in notice.headers


def test_anonymous_pilot_can_only_see_public_routes(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/signin"
    signin = client.get("/signin")
    assert signin.status_code == 200
    assert signin.headers["Referrer-Policy"] == "same-origin"
    assert client.get("/privacy").status_code == 200
    assert client.get("/api/health").status_code == 200
    assert client.get("/docs").status_code == 401
    assert client.get("/api/new-route").status_code == 401
    rejected = client.post("/api/analyze", content=b"irrelevant invalid data")
    assert rejected.status_code == 401
    assert rejected.headers["X-BharatDoc-Pilot"] == "signin"
    assert rejected.headers["Cache-Control"] == "no-store"


def test_signin_supports_browser_cookie_and_same_origin_writes(client):
    signed_in = sign_in(client)
    assert signed_in.status_code == 303
    assert signed_in.headers["location"] == "/"
    cookie = signed_in.headers["set-cookie"]
    assert cookie.startswith(COOKIE_NAME + "=")
    assert "HttpOnly" in cookie and "Secure" in cookie and "Path=/" in cookie
    assert "SameSite=strict" in cookie and "Domain=" not in cookie
    assert signed_in.headers["Cache-Control"] == "no-store"
    home = client.get("/")
    assert home.json()["workbench"] and home.headers["Cache-Control"] == "no-store"
    assert client.get("/api/new-route").json()["protected"]
    assert client.post("/api/analyze", headers={"Origin": ORIGIN}).json()["mode"] == "mock"
    assert client.post("/api/analyze").status_code == 403
    assert client.post("/api/analyze", headers={"Origin": "https://adjacent.pilot.test"}).status_code == 403


def test_logout_requires_same_origin_and_revokes_older_cookie(client):
    assert sign_in(client).status_code == 303
    old_session = client.cookies.get(COOKIE_NAME)
    assert client.post("/signout", headers={"Origin": "https://not-pilot.test"}).status_code == 403
    logout = client.post("/signout", headers={"Origin": ORIGIN}, follow_redirects=False)
    assert logout.status_code == 303
    assert logout.headers["location"] == "/signin"
    assert "Max-Age=0" in logout.headers["set-cookie"]
    assert client.get("/api/new-route").status_code == 401
    client.cookies.set(COOKIE_NAME, old_session)
    assert client.get("/api/new-route").status_code == 401


def test_signin_rejects_wrong_origin_and_bounds_body(client):
    assert sign_in(client, origin=None).status_code == 403
    assert sign_in(client, origin="https://adjacent.pilot.test").status_code == 403
    assert client.cookies.get(COOKIE_NAME) is None
    response = client.post(
        "/signin", data={"username": USER, "password": "x" * 5000}, headers={"Origin": ORIGIN},
    )
    assert response.status_code == 413


def test_invalid_credentials_are_generic_and_throttled(client):
    wrong = sign_in(client, password="wrong password")
    unknown = sign_in(client, username="another-synthetic-user")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.text == unknown.text
    assert USER not in wrong.text
    assert "set-cookie" not in wrong.headers
    for _ in range(6):
        assert sign_in(client, password="wrong password").status_code == 401
    limited = sign_in(client)
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) > 0


def test_idle_and_absolute_session_limits():
    sessions = Sessions()
    idle = sessions.new(USER, now=0)
    assert sessions.get(idle, now=IDLE_TTL) is None
    active = sessions.new(USER, now=1)
    for now in range(1, SESSION_TTL, IDLE_TTL - 1):
        assert sessions.get(active, now=now).user == USER
    assert sessions.get(active, now=SESSION_TTL + 1) is None


def test_explicit_opt_in_with_bad_config_fails_closed(monkeypatch, credential):
    monkeypatch.setenv("BDI_PILOT_AUTH", "typo")
    with pytest.raises(RuntimeError, match="must be 1 or 0"):
        load_pilot_config()
    monkeypatch.setenv("BDI_PILOT_AUTH", "1")
    monkeypatch.setenv("BDI_PILOT_ORIGIN", "http://pilot.test")
    with pytest.raises(RuntimeError, match="exact HTTPS origin"):
        load_pilot_config()
    monkeypatch.setenv("BDI_PILOT_ORIGIN", ORIGIN)
    monkeypatch.setenv("BDI_PILOT_USERS_JSON", "{}")
    with pytest.raises(RuntimeError, match="JSON object"):
        load_pilot_config()
    value = f"{credential.salt.hex()}:{credential.digest.hex()}"
    monkeypatch.setenv("BDI_PILOT_USERS_JSON", json.dumps({USER: value}))
    assert load_pilot_config().users[USER].matches(PASSWORD)
    monkeypatch.setenv("BDI_PILOT_AUTH", "0")
    assert load_pilot_config() is None
