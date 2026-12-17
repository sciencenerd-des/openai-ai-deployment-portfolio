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


LIVE = type("S", (), {"use_mock": False, "mode": "live"})()


@pytest.fixture
def live_mode(monkeypatch):
    """Pretend live mode with a fake agent that records how it was called."""
    import sys
    import types

    from app.mock import mock_extract

    calls = {"runs": [], "model_calls": 2, "fail": False}

    async def fake_run_extraction(*, image_bytes=None, text=None, mime="image/png", max_turns=4):
        calls["runs"].append(max_turns)
        if calls["fail"]:
            raise RuntimeError("model error")
        return mock_extract(text), calls["model_calls"]

    fake_agent = types.ModuleType("app.agent")
    fake_agent.run_extraction = fake_run_extraction
    monkeypatch.setitem(sys.modules, "app.agent", fake_agent)
    monkeypatch.setattr("app.pipeline.settings", LIVE)
    monkeypatch.setattr("app.main.settings", LIVE)
    monkeypatch.setattr(guards, "MODEL_CALLS_PER_EXTRACTION", 4)
    return calls


def test_budget_counts_each_model_call_not_each_extraction(live_mode, monkeypatch):
    budget = guards.DailyBudget(limit=100)
    monkeypatch.setattr(guards, "live_budget", budget)
    live_mode["model_calls"] = 3  # e.g. a tool call and two more turns

    r = client.post("/api/analyze", data={"text": "normal invoice"})

    assert r.status_code == 200
    assert live_mode["runs"] == [4]  # the agent run is capped at the allowance
    assert budget.used == 3  # charged for the calls made, unused ones returned


def test_failed_extraction_counts_its_whole_allowance(live_mode, monkeypatch):
    budget = guards.DailyBudget(limit=100)
    monkeypatch.setattr(guards, "live_budget", budget)
    live_mode["fail"] = True

    with pytest.raises(RuntimeError):
        client.post("/api/analyze", data={"text": "normal invoice"})

    assert budget.used == 4


def test_batch_reserves_whole_allowance_before_any_work(live_mode, monkeypatch):
    budget = guards.DailyBudget(limit=6)  # covers one document (4), not two (8)
    monkeypatch.setattr(guards, "live_budget", budget)

    r = client.post("/api/analyze/batch", json={"texts": ["normal invoice", "dirty"]})

    assert r.status_code == 429
    assert live_mode["runs"] == []  # nothing was sent to the model
    assert budget.used == 0


def test_batch_within_budget_returns_unused_calls(live_mode, monkeypatch):
    budget = guards.DailyBudget(limit=8)
    monkeypatch.setattr(guards, "live_budget", budget)

    r = client.post("/api/analyze/batch", json={"texts": ["normal invoice", "dirty"]})

    assert r.status_code == 200
    assert len(r.json()) == 2
    assert budget.used == 4  # two documents x two model calls each


def test_budget_exhausted_returns_429(live_mode, monkeypatch):
    budget = guards.DailyBudget(limit=3)  # less than one extraction's allowance
    monkeypatch.setattr(guards, "live_budget", budget)

    r = client.post("/api/analyze", data={"text": "normal invoice"})

    assert r.status_code == 429
    assert live_mode["runs"] == []


def test_zero_model_turn_limit_switches_the_app_cap_off():
    assert guards.model_calls_limit(3) == 3
    # 0 means no app cap: the SDK's own limit applies, never a 1-call cap that
    # would break an extraction needing a tool call and a final answer.
    assert guards.model_calls_limit(0) == guards.SDK_DEFAULT_MAX_TURNS


def test_zero_model_turn_limit_lets_tool_call_extractions_finish(live_mode, monkeypatch):
    budget = guards.DailyBudget(limit=100)
    monkeypatch.setattr(guards, "live_budget", budget)
    monkeypatch.setattr(guards, "MODEL_CALLS_PER_EXTRACTION", guards.model_calls_limit(0))
    live_mode["model_calls"] = 2  # validate_gstin tool call, then the answer

    r = client.post("/api/analyze", data={"text": "normal invoice"})

    assert r.status_code == 200
    assert live_mode["runs"] == [guards.SDK_DEFAULT_MAX_TURNS]
    assert budget.used == 2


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


def test_live_image_upload_runs_outside_the_event_loop(live_mode, monkeypatch):
    budget = guards.DailyBudget(limit=100)
    monkeypatch.setattr(guards, "live_budget", budget)

    r = client.post(
        "/api/analyze/batch-files",
        files=[
            ("files", ("a.png", b"img-a", "image/png")),
            ("files", ("b.png", b"img-b", "image/png")),
        ],
    )

    assert r.status_code == 200
    assert len(live_mode["runs"]) == 2
    assert budget.used == 4
