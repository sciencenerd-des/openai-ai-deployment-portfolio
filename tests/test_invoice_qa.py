"""Offline tests for invoice-image QA and its live-mode guards."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from evals import run_invoice_qa as qa

ROOT = Path(__file__).resolve().parents[1]


def command(*args, env=None):
    clean = {k: v for k, v in os.environ.items() if k not in {
        "CI", "USE_MOCK", "OPENAI_API_KEY", "BDI_QA_OPENAI_API_KEY", "BDI_PILOT_AUTH",
    }}
    clean.update(env or {})
    return subprocess.run(
        [sys.executable, "-m", "evals.run_invoice_qa", *args], cwd=ROOT,
        capture_output=True, text=True, env=clean, timeout=30,
    )


def test_offline_replays_five_actual_multipart_requests():
    result = command(env={"OPENAI_API_KEY": "not-a-qa-key", "USE_MOCK": "0"})
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["mode"] == "mock" and report["case_count"] == 5
    assert report["field_metrics"] is None
    assert report["process_call_cap"] == report["budget_units_charged"] == 0
    assert all(case["http_status"] == 200 and case["response_verified"] for case in report["cases"])
    damaged = next(c for c in report["cases"] if c["case"] == "incorrect-printed-values")
    assert damaged["truth_validator_codes"] == [
        "grand_total_mismatch", "gstin_invalid", "line_amount_mismatch", "subtotal_mismatch",
    ]


@pytest.mark.parametrize(("args", "env", "expected"), [
    (["--live", "--case", "intra-state"], {}, "--max-calls 4"),
    (["--live", "--max-calls", "20"], {}, "intra-state first stage"),
    (["--live", "--case", "hindi", "--max-calls", "4"], {}, "intra-state first stage"),
    (["--live", "--case", "intra-state", "--max-calls", "4"], {"CI": "true"}, "disabled in CI"),
    (["--live", "--case", "intra-state", "--max-calls", "4"], {"USE_MOCK": "1"}, "Unset USE_MOCK"),
    (["--live", "--case", "intra-state", "--max-calls", "4"], {"OPENAI_API_KEY": "ordinary-key"}, "requires a dedicated"),
    ([], {"BDI_PILOT_AUTH": "1"}, "fresh local shell"),
])
def test_live_and_host_guards(args, env, expected):
    result = command(*args, env=env)
    assert result.returncode == 2 and expected in result.stderr


def test_scoring_preserves_leading_zeros_absence_and_hindi():
    specs = {fixture.id: fixture.spec for fixture in qa.fixtures()}
    spec = specs["receipt-no-gstin"]
    truth = qa.truth_document(spec).model_dump()
    assert all(qa.score_case(spec, truth).values())
    truth.update(invoice_number="83", supplier_gstin="INVENTED")
    del truth["buyer_gstin"]
    truth["line_items"].append(truth["line_items"][0])
    assert [k for k, passed in qa.score_case(spec, truth).items() if not passed] == [
        "invoice_number", "supplier_gstin", "buyer_gstin", "line_items.count",
    ]
    spec = specs["hindi"]
    truth = qa.truth_document(spec).model_dump()
    assert qa.score_case(spec, truth)["line_items.0.description"]
    truth["line_items"][0]["description"] = "Cotton bag"
    truth["grand_total"] += 0.01
    assert not qa.score_case(spec, truth)["line_items.0.description"]
    assert not qa.score_case(spec, truth)["grand_total"]


def test_modified_fixture_is_rejected(tmp_path, monkeypatch):
    for source in qa.DATA.iterdir():
        (tmp_path / source.name).write_bytes(source.read_bytes())
    with (tmp_path / "hindi.png").open("ab") as output:
        output.write(b"tampered")
    monkeypatch.setattr(qa, "DATA", tmp_path)
    with pytest.raises(ValueError, match="hindi"):
        qa.fixtures()


@pytest.mark.parametrize("mismatch", [False, True])
def test_live_wiring_with_fake_sdk_http_transport(mismatch):
    pytest.importorskip("agents")
    # Fresh process, no credential or actual network request: intercept the SDK
    # request and let its structured-output parser read a synthetic response.
    program = """
import base64, json, os, sys
import agents
try:
    import httpx2 as httpx
except ImportError:
    import httpx
from openai import AsyncOpenAI
from evals import run_invoice_qa as qa

original = agents.set_default_openai_client
requests = []

def transport(req):
    requests.append(str(req.url))
    assert str(req.url) == "https://api.openai.com/v1/responses"
    payload = json.loads(req.content)
    parts = [part for msg in payload["input"] for part in msg.get("content", [])]
    png = next(part["image_url"] for part in parts if part["type"] == "input_image")
    assert base64.b64decode(png.split(",")[1]) == qa.fixtures()[0].image
    assert payload["text"]["format"]["type"] == "json_schema"
    assert payload["text"]["format"]["strict"] is True
    assert payload["model"] == "gpt-6-luna"
    assert payload["reasoning"]["effort"] == "none"
    assert payload["max_output_tokens"] == 1024
    assert payload["store"] is False
    content = qa.truth_document(qa.fixtures()[0].spec).model_dump()
    if sys.argv[1] == "True":
        content["invoice_number"] = "WRONG"
    content = json.dumps(content)
    return httpx.Response(200, json={
        "id": "resp_synthetic", "object": "response", "created_at": 1.0,
        "model": "gpt-6-luna", "status": "completed", "parallel_tool_calls": False,
        "tool_choice": "auto", "tools": [],
        "output": [{"type": "message", "id": "msg_synthetic", "role": "assistant",
                    "status": "completed", "content": [
                        {"type": "output_text", "text": content, "annotations": []}]}],
        "usage": {"input_tokens": 2, "input_tokens_details": {"cached_tokens": 0},
                  "output_tokens": 2, "output_tokens_details": {"reasoning_tokens": 0},
                  "total_tokens": 4},
    })

def install(client, *, use_for_tracing):
    assert not use_for_tracing and client.max_retries == 0
    original(AsyncOpenAI(
        base_url="https://api.openai.com/v1", api_key="synthetic-not-a-real-key", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)),
    ), use_for_tracing=False)
agents.set_default_openai_client = install
for name in ("CI", "USE_MOCK", "BDI_PILOT_AUTH"):
    os.environ.pop(name, None)
for name in tuple(os.environ):
    if name.lower() in {"all_proxy", "http_proxy", "https_proxy"}:
        os.environ.pop(name)
os.environ["BDI_QA_OPENAI_API_KEY"] = "synthetic-not-a-real-key"
assert qa.main(["--live", "--case", "intra-state", "--max-calls", "4"]) == int(sys.argv[1] == "True")
assert len(requests) == 1
"""
    result = subprocess.run([sys.executable, "-c", program, str(mismatch)], cwd=ROOT,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["mode"] == "live"
    assert report["process_call_cap"] == 4 and report["budget_units_charged"] == 1
    assert report["output_tokens_cap_for_process"] == 4096
    assert report["synthetic_quality_gate_passed"] is (not mismatch)
    assert report["cases"][0]["field_mismatches"] == (["invoice_number"] if mismatch else [])
