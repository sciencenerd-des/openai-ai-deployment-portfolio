"""Private BharatDoc invoice-image smoke QA. The default never calls a provider."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import time
import unicodedata

DATA = Path(__file__).resolve().parent / "invoice_qa"
CASES = frozenset({
    "intra-state", "inter-state", "incorrect-printed-values", "receipt-no-gstin", "hindi",
})
MAX_FIXTURE_BYTES = 512 * 1024
FIRST_STAGE = frozenset({"intra-state"})
SECOND_STAGE = CASES - FIRST_STAGE
TURNS_PER_CASE = 4
PILOT_MODEL = "gpt-6-luna"
MAX_OUTPUT_TOKENS_PER_CALL = 1024
NON_VALIDATOR_CODES = {"gstin_cancelled", "gstin_unverified", "gstin_name_mismatch", "irn_mismatch"}
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MISSING = object()


@dataclass(frozen=True)
class Fixture:
    spec: dict
    image: bytes

    @property
    def id(self) -> str:
        return self.spec["id"]


def fixtures() -> list[Fixture]:
    entries = json.loads((DATA / "cases.json").read_text(encoding="utf-8"))
    if len(entries) != len(CASES) or {item["id"] for item in entries} != CASES:
        raise ValueError("Only the five bundled synthetic cases are allowed.")
    result = []
    for item in entries:
        path = DATA / (item["id"] + ".png")
        if path.is_symlink():
            raise ValueError(f"{item['id']}: symlinks are not allowed")
        with path.open("rb") as inp:
            image = inp.read(MAX_FIXTURE_BYTES + 1)
        if not (PNG_MAGIC == image[:8] and 8 < len(image) <= MAX_FIXTURE_BYTES
                and sha256(image).hexdigest() == item["sha256"]):
            raise ValueError(f"{item['id']}: invalid, oversize, or changed synthetic image")
        result.append(Fixture(item, image))
    return result


def path_value(data, path):
    for key in path.split("."):
        if isinstance(data, list) and key.isdigit():
            index = int(key)
            if index < len(data):
                data = data[index]
                continue
        if isinstance(data, dict) and key in data:
            data = data[key]
        else:
            return MISSING
    return data


def fields_match(expected, actual) -> bool:
    if actual is MISSING:
        return False
    if expected is None:
        return actual is None
    if isinstance(expected, (int, float)):
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False
        try:
            a, b = Decimal(str(actual)), Decimal(str(expected))
            return a.is_finite() and abs(a - b) <= Decimal("0.005")
        except InvalidOperation:
            return False
    if not isinstance(actual, str):
        return False
    normalize = lambda value: " ".join(unicodedata.normalize("NFC", value).split())
    return normalize(expected) == normalize(actual)


def score_case(spec: dict, extracted: dict) -> dict[str, bool]:
    grades = {
        field: fields_match(expected, path_value(extracted, field))
        for field, expected in spec["fields"].items()
    }
    items = extracted.get("line_items")
    grades["line_items.count"] = isinstance(items, list) and len(items) == spec["line_count"]
    return grades


def truth_document(spec):
    """Convert manually specified field labels into a validator input."""
    from app.schemas import ExtractedInvoice

    nested = {"line_items": [{} for _ in range(spec["line_count"])]}
    for path, value in spec["fields"].items():
        keys = path.split(".")
        if len(keys) == 1:
            nested[keys[0]] = value
        elif keys[0] == "line_items":
            nested["line_items"][int(keys[1])][keys[2]] = value
        else:
            nested.setdefault(keys[0], {})[keys[1]] = value
    return ExtractedInvoice.model_validate(nested)


def configure(*, live: bool, selected: int, model: str) -> None:
    """Set these only in the dedicated CLI process, before importing the app."""
    if "app.config" in sys.modules or "app.guards" in sys.modules:
        raise RuntimeError("Run invoice QA in a fresh CLI process.")
    os.environ.update(
        USE_MOCK="0" if live else "1",
        BDI_MODEL=model,
        BDI_LIVE_CALLS_PER_DAY=str(selected * TURNS_PER_CASE),
        BDI_MAX_MODEL_TURNS=str(TURNS_PER_CASE),
        BDI_MAX_UPLOAD_BYTES=str(MAX_FIXTURE_BYTES),
        BDI_RATE_LIMIT_PER_MINUTE=str(selected + 1),
        OPENAI_AGENTS_DISABLE_TRACING="1",
    )
    if not live:
        os.environ.pop("OPENAI_API_KEY", None)
        return

    from agents import set_default_openai_client, set_tracing_disabled
    from agents.tracing import set_trace_provider
    from agents.tracing.provider import DefaultTraceProvider
    from openai import AsyncOpenAI, DefaultAsyncHttpxClient
    from openai.types.shared.reasoning import Reasoning

    # Dedicated QA key only; never fall back to a configured deployment key.
    key = os.environ.pop("BDI_QA_OPENAI_API_KEY")
    os.environ["OPENAI_API_KEY"] = key
    # Install a provider with no exporter; do not initialize the SDK default
    # exporter/client (which can read unrelated proxy configuration).
    set_trace_provider(DefaultTraceProvider())
    set_tracing_disabled(True)
    set_default_openai_client(
        AsyncOpenAI(
            api_key=key,
            base_url="https://api.openai.com/v1",
            timeout=60.0,
            max_retries=0,
            http_client=DefaultAsyncHttpxClient(timeout=60.0),
        ),
        use_for_tracing=False,
    )

    # This process reaches the actual ASGI handler but never changes hosted
    # configuration. Bind the QA run to the settings intended for a pilot.
    from app import agent as live_agent

    original_build_agent = live_agent.build_agent

    def build_qa_agent():
        agent = original_build_agent()
        agent.model_settings = replace(
            agent.model_settings, max_tokens=MAX_OUTPUT_TOKENS_PER_CALL,
            reasoning=Reasoning(effort="none"), store=False,
        )
        return agent

    live_agent.build_agent = build_qa_agent


def run(selected: list[Fixture], *, live: bool, model: str) -> tuple[dict, bool]:
    configure(live=live, selected=len(selected), model=model)
    from fastapi.testclient import TestClient

    from app.guards import live_budget
    from app.main import app
    from app.validators import validate_document

    metrics = defaultdict(Counter)
    results = []
    successful = True
    mode = "live" if live else "mock"
    with TestClient(app, raise_server_exceptions=False) as client:
        if client.get("/api/health").json()["mode"] != mode:
            raise RuntimeError("ASGI application mode does not match requested benchmark mode.")
        for fixture in selected:
            spec = fixture.spec
            truth_codes = {a.code for a in validate_document(truth_document(spec))}
            if truth_codes != set(spec["validator_codes"]):
                raise ValueError(f"{fixture.id}: validator regression against labelled truth")
            started = time.perf_counter()
            response = client.post("/api/analyze", files={
                "file": (fixture.id + ".png", fixture.image, "image/png")
            })
            latency = round((time.perf_counter() - started) * 1000)
            entry = {
                "case": fixture.id, "layout": spec["layout"], "http_status": response.status_code,
                "duration_ms": latency, "truth_validator_codes": sorted(truth_codes),
            }
            payload = response.json() if response.status_code == 200 else {}
            verified = payload.get("mode") == mode and isinstance(payload.get("extracted"), dict)
            successful &= verified
            entry["response_verified"] = verified
            if live:
                grades = score_case(spec, payload.get("extracted", {}) if verified else {})
                fields = {**spec["fields"], "line_items.count": spec["line_count"]}
                for field, matched in grades.items():
                    bucket = re.sub(r"\.\d+\.", ".*.", field)
                    for name in ("overall", "printed_or_present" if fields[field] is not None
                                 else "expected_absent", bucket):
                        metrics[name]["checks"] += 1
                        metrics[name]["matched"] += int(matched)
                entry["fields_checked"] = len(grades)
                entry["field_mismatches"] = [name for name, matched in grades.items() if not matched]
                if verified:
                    app_codes = {item["code"] for item in payload.get("anomalies", [])}
                    # Registry/IRN warnings are a separate layer from validation of printed fields.
                    entry["missing_expected_validator_codes"] = sorted(truth_codes - app_codes)
                    entry["additional_anomaly_codes"] = sorted(app_codes - truth_codes)
                    exact_codes = (app_codes - NON_VALIDATOR_CODES) == truth_codes
                else:
                    exact_codes = False
                entry["synthetic_quality_gate_passed"] = verified and all(grades.values()) and exact_codes
                successful &= entry["synthetic_quality_gate_passed"]
            results.append(entry)
    report = {
        "mode": mode,
        "scope": "Synthetic image OCR smoke test, not a production readiness measure" if live
        else "Offline multipart/validator wiring only: no OCR score and no provider call",
        "case_count": len(results),
        "model": model if live else None,
        "process_call_cap": len(selected) * TURNS_PER_CASE if live else 0,
        "budget_units_charged": live_budget.used if live else 0,
        "output_tokens_cap_per_call": MAX_OUTPUT_TOKENS_PER_CALL if live else 0,
        "output_tokens_cap_for_process": len(selected) * TURNS_PER_CASE * MAX_OUTPUT_TOKENS_PER_CALL if live else 0,
        "synthetic_quality_gate_passed": successful if live else None,
        "field_metrics": {
            key: {**value, "match_rate": round(value["matched"] / value["checks"], 4)}
            for key, value in sorted(metrics.items())
        } if live else None,
        "cases": results,
    }
    return report, successful


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=sorted(CASES),
                        help="Select a bundled fixture; repeat for multiple cases.")
    parser.add_argument("--live", action="store_true",
                        help="Allow paid OpenAI requests for the selected synthetic PNGs only.")
    parser.add_argument("--max-calls", type=int,
                        help="Required with --live: explicit acknowledgement of the maximum calls.")
    parser.add_argument("--model", default=PILOT_MODEL, choices=[PILOT_MODEL],
                        help="QA model (live only); no fallback model is used.")
    args = parser.parse_args(argv)
    selected_ids = set(args.case or CASES)
    cap = len(selected_ids) * TURNS_PER_CASE
    if os.environ.get("BDI_PILOT_AUTH", "").strip().lower() not in {"", "0", "false", "no", "off"}:
        parser.error("Run QA in a fresh local shell without the server's BDI_PILOT_AUTH setting.")
    if args.live:
        if selected_ids not in (FIRST_STAGE, SECOND_STAGE):
            parser.error("Select the intra-state first stage or explicitly select the other four fixtures.")
        if args.max_calls != cap:
            parser.error(f"--live for this selection requires --max-calls {cap}.")
        if os.environ.get("CI"):
            parser.error("--live is disabled in CI.")
        if os.environ.get("USE_MOCK", "").lower() in {"1", "true", "yes"}:
            parser.error("Unset USE_MOCK explicitly before requesting --live.")
        if not os.environ.get("BDI_QA_OPENAI_API_KEY", "").strip():
            parser.error("--live requires a dedicated BDI_QA_OPENAI_API_KEY.")
    elif args.max_calls is not None:
        parser.error("--max-calls is only valid with --live.")
    try:
        selected = [fixture for fixture in fixtures() if fixture.id in selected_ids]
        report, successful = run(selected, live=args.live, model=args.model)
    except Exception as exc:
        # Do not print SDK exceptions, request headers, or any extracted data.
        print(f"Invoice QA failed ({type(exc).__name__}). Check setup, fixture integrity and dependencies.",
              file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
