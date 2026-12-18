"""Transport fakes only: no provider endpoint, production key or client record."""
import base64
import json

import httpx
import pytest

from evals import run_claude_invoice_qa as claude
from evals.run_invoice_qa import fixtures, truth_document


def test_offline_uses_pinned_shared_corpus():
    cases = fixtures()
    result, ok = claude.evaluate(cases)
    assert ok
    assert result["mode"] == "offline_manifest_only"
    assert result["calls_attempted"] == 0
    assert result["case_count"] == 5
    assert result["field_checks"] is None
    assert result["estimated_usd_successful_responses"] == "0"
    assert [r["image_sha256"] for r in result["results"]] == [f.spec["sha256"] for f in cases]


def dummy_response(payload, stop="end_turn"):
    return {"type": "message", "role": "assistant", "stop_reason": stop,
            "model": claude.MODEL, "content": [{"type": "text", "text": json.dumps(payload)}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}}


def test_same_image_and_schema_and_positive_and_negative_controls():
    cases = fixtures()
    index = 0

    def handler(request):
        nonlocal index
        fixture = cases[index]
        assert str(request.url) == claude.URL
        wire = json.loads(request.content)
        first, second = wire["messages"][0]["content"]
        assert base64.b64decode(first["source"]["data"]) == fixture.image
        assert first["source"]["media_type"] == "image/png"
        assert second["text"] == claude.PROMPT
        assert wire["model"] == claude.MODEL and wire["max_tokens"] == claude.CAP
        schema = wire["output_config"]["format"]["schema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        for definition in schema["$defs"].values():
            assert definition["additionalProperties"] is False
        assert "tools" not in wire
        document = truth_document(fixture.spec).model_dump()
        if fixture.id == "incorrect-printed-values":
            # Simulate a model silently correcting the illegible GSTIN: the
            # original invalid-GSTIN anomaly must now count as missed.
            del document["supplier_gstin"]
        index += 1
        return httpx.Response(200, json=dummy_response(document))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result, ok = claude.evaluate(cases, client)
    assert not ok and result["calls_attempted"] == 5 and index == 5
    assert result["field_checks"] > result["field_matches"]
    tampered = next(r for r in result["results"] if r["case"] == "incorrect-printed-values")
    assert "supplier_gstin" in tampered["field_mismatches"]
    assert tampered["missed_anomalies"]
    assert float(result["estimated_usd_successful_responses"]) == 0.0225


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
def test_stops_after_unusable_response_without_retry(stop):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=dummy_response({}, stop))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result, ok = claude.evaluate(fixtures(), client)
    assert not ok and len(calls) == 1 and result["calls_attempted"] == 1
    assert result["results"][0]["billing_status"] == "unknown"
    assert result["estimated_usd_successful_responses"] is None


def test_cli_refuses_ci_even_with_dedicated_key(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv(claude.KEY_NAME, "synthetic-placeholder")
    with pytest.raises(SystemExit) as err:
        claude.main(["--case", "intra-state", "--live", "--max-calls", "1"])
    assert err.value.code == 2


def test_no_fallback_to_deployment_key(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("USE_MOCK", raising=False)
    monkeypatch.delenv("BDI_PILOT_AUTH", raising=False)
    monkeypatch.delenv(claude.KEY_NAME, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-placeholder")
    with pytest.raises(SystemExit) as err:
        claude.main(["--case", "intra-state", "--live", "--max-calls", "1"])
    assert err.value.code == 2
