"""Tests for the public-API abuse limits (mock mode, no network)."""

import os

os.environ["USE_MOCK"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import guards  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)


@pytest.fixture(autouse=True)
def fresh_limiter(monkeypatch):
    monkeypatch.setattr(guards, "request_limiter", guards.RateLimiter(30))


def test_rate_limiter_blocks_after_limit_and_recovers():
    limiter = guards.RateLimiter(limit=2, window=60)
    assert limiter.hit("a", now=0) is None
    assert limiter.hit("a", now=1) is None
    assert limiter.hit("a", now=2) is not None
    assert limiter.hit("b", now=2) is None  # other clients are unaffected
    assert limiter.hit("a", now=61) is None  # window has passed


def test_api_returns_429_when_rate_limited(monkeypatch):
    monkeypatch.setattr(guards, "request_limiter", guards.RateLimiter(2))
    assert client.post("/api/analyze", data={"text": "normal invoice"}).status_code == 200
    assert client.post("/api/analyze", data={"text": "normal invoice"}).status_code == 200
    r = client.post("/api/analyze", data={"text": "normal invoice"})
    assert r.status_code == 429
    assert "Retry-After" in r.headers
    # Reads are not limited.
    assert client.get("/api/health").status_code == 200


def test_daily_budget_caps_live_calls():
    budget = guards.DailyBudget(limit=2)
    assert budget.consume() and budget.consume()
    assert not budget.consume()
    assert guards.DailyBudget(limit=0).consume()  # 0 switches the cap off


def test_live_budget_exhaustion_returns_429(monkeypatch):
    def exhausted():
        raise guards.LiveBudgetExceeded()

    monkeypatch.setattr("app.pipeline.consume_live_call", exhausted)
    monkeypatch.setattr(
        "app.pipeline.settings",
        type("S", (), {"use_mock": False, "mode": "live"})(),
    )
    r = client.post("/api/analyze", data={"text": "normal invoice"})
    assert r.status_code == 429


def test_rejects_oversized_upload(monkeypatch):
    monkeypatch.setattr(guards, "MAX_UPLOAD_BYTES", 10)
    r = client.post("/api/analyze", files={"file": ("a.png", b"x" * 11, "image/png")})
    assert r.status_code == 413


def test_rejects_non_image_upload():
    r = client.post("/api/analyze", files={"file": ("a.html", b"<b>", "text/html")})
    assert r.status_code == 415
    r = client.post(
        "/api/analyze/batch-files",
        files=[("files", ("a.svg", b"<svg/>", "image/svg+xml"))],
    )
    assert r.status_code == 415


def test_rejects_overlong_text(monkeypatch):
    monkeypatch.setattr(guards, "MAX_TEXT_CHARS", 5)
    assert client.post("/api/analyze", data={"text": "123456"}).status_code == 413
    assert client.post("/api/analyze/batch", json={"texts": ["ok", "123456"]}).status_code == 413


def test_forwarded_header_only_trusted_when_enabled(monkeypatch):
    class Req:
        headers = {"x-forwarded-for": "6.6.6.6, 1.2.3.4"}
        client = type("C", (), {"host": "10.0.0.1"})()

    monkeypatch.setattr(guards, "TRUST_PROXY_HEADERS", False)
    assert guards.client_key(Req()) == "10.0.0.1"
    monkeypatch.setattr(guards, "TRUST_PROXY_HEADERS", True)
    assert guards.client_key(Req()) == "1.2.3.4"
