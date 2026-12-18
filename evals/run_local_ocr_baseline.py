"""Zero-provider, fixture-layout Tesseract baseline. Never calls an AI API."""
from __future__ import annotations

import argparse
from datetime import date
import json
import platform
import re
from statistics import median
import subprocess
from time import perf_counter_ns

from app.schemas import ExtractedInvoice
from app.validators import validate_document
from evals.run_invoice_qa import MISSING, fixtures, path_value, score_case, truth_document

MONEY = r"[0-9][0-9,]*\.[0-9]{2}"
ROW = re.compile(r"^(.+?)\s+(\d{4,8}|[-—–])\s+(\d+(?:\.\d+)?)\s+(" + MONEY + r")\s+(" + MONEY + r")$")
MONTH = {m.casefold(): i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}
TOTALS = {
    "subtotal": r"subtotal|उप\s*योग",
    "total_tax": r"total\s*tax|कुल\s*कर",
    "grand_total": r"grand\s*total|कुल\s*राशि",
    "cgst": "cgst", "sgst": "sgst", "igst": "igst",
}


def as_date(text):
    match = re.fullmatch(r"(\d{1,2})[/.-]([A-Za-z]{3}|\d{1,2})[/.-](\d{4})", text.strip())
    if match:
        day, month, year = match.groups()
        try:
            return date(int(year), int(month) if month.isdigit() else MONTH[month.casefold()], int(day)).isoformat()
        except (KeyError, ValueError):
            pass
    return None


def parse(text):
    """Parse pixels' OCR text using only visible labels and row shapes, not case IDs or expected values."""
    raw_lines = [s.strip() for s in text.splitlines() if s.strip()]
    joined = "\n".join(raw_lines)
    out = {"line_items": []}
    def capture(pattern):
        match = re.search(pattern, joined, flags=re.IGNORECASE | re.MULTILINE)
        return match.group(1).strip() if match else None
    if re.search(r"[\u0900-\u097f]", joined):
        out["detected_language"] = "hi"
    elif re.search(r"[a-zA-Z]", joined):
        out["detected_language"] = "en"
    if re.search(r"gst\s+tax\s+invoice|जीएसटी\s*कर\s*चालान", joined, re.I):
        out["document_type"] = "tax_invoice"
    elif re.search(r"sales\s+receipt|बिक्री\s*रसीद", joined, re.I):
        out["document_type"] = "receipt"
    for key, pattern in {
        "invoice_number": r"(?:invoice\s*no[.]?|चालान\s*संख्या)\s*:\s*([A-Z0-9-]+)",
        "supplier_gstin": r"(?:supplier\s*gstin|आपूर्तिकर्ता\s*GSTIN)\s*:\s*([A-Z0-9]+)",
        "buyer_gstin": r"(?:buyer\s*gstin|क्रेता\s*GSTIN)\s*:\s*([A-Z0-9]+)",
        "invoice_date": r"(?:\bdate|दिनांक)\s*:\s*([0-9][A-Za-z0-9/.-]+)",
    }.items():
        value = capture(pattern)
        if key.endswith("gstin"):
            if value is not None:
                out[key] = value
            elif "document_type" in out and not re.search(pattern.split(r"\s*:")[0], joined, re.I):
                # Absence only when we detected a supported document type and no corresponding label.
                out[key] = None
        elif value:
            if key == "invoice_date":
                if parsed := as_date(value):
                    out[key] = parsed
            else:
                out[key] = value
    for i, line in enumerate(raw_lines[:-1]):
        if re.fullmatch(r"supplier|आपूर्तिकर्ता", line, re.I):
            # Right-aligned metadata may share the OCR line with the supplier.
            candidate = re.split(r"(?:\bdate|दिनांक)\s*:", raw_lines[i+1], maxsplit=1, flags=re.I)[0].strip()
            if candidate:
                out["supplier_name"] = candidate
            break
    for key, label in TOTALS.items():
        value = capture(r"^(?:" + label + r")\s+(?:INR\s+)?(" + MONEY + r")\s*$")
        if value is not None:
            number = float(value.replace(",", ""))
            if key in {"cgst", "sgst", "igst"}:
                out.setdefault("tax_breakup", {})[key] = number
            else:
                out[key] = number
    if re.search(r"\bINR\b", joined):
        out["currency"] = "INR"
    for line in raw_lines:
        match = ROW.fullmatch(line)
        if match:
            desc, hsn, qty, rate, amount = match.groups()
            out["line_items"].append(dict(
                description=desc, hsn_sac=hsn if hsn.isdigit() else None,
                quantity=float(qty), unit_price=float(rate.replace(",", "")),
                amount=float(amount.replace(",", ""))))
    return out


def evaluate(fixture, extracted):
    spec = fixture.spec
    wanted = set(spec["validator_codes"])
    from_truth = {a.code for a in validate_document(truth_document(spec))}
    observed = {a.code for a in validate_document(ExtractedInvoice.model_validate(extracted))}
    grades = score_case(spec, extracted)
    errors = {}
    for field, matched in grades.items():
        if matched:
            continue
        actual = len(extracted["line_items"]) if field == "line_items.count" else path_value(extracted, field)
        expected = spec["line_count"] if field == "line_items.count" else spec["fields"][field]
        errors[field] = {"expected": expected, "observed": None if actual is MISSING else actual,
                         "error": "missing" if actual is MISSING else "wrong"}
    return {"case": fixture.id, "layout": spec["layout"], "fields_checked": len(grades),
            "fields_matched": sum(grades.values()), "field_errors": errors,
            "expected_validator_codes": sorted(wanted), "observed_validator_codes": sorted(observed),
            "missed_validator_codes": sorted(wanted - observed), "extra_validator_codes": sorted(observed - wanted),
            "oracle_missed_validator_codes": sorted(wanted - from_truth),
            "oracle_extra_validator_codes": sorted(from_truth - wanted)}


def run_ocr(binary, image, languages):
    cmd = [binary, "stdin", "stdout", "-l", languages, "--psm", "6"]
    result = subprocess.run(cmd, input=image, check=True, capture_output=True, timeout=20)
    return result.stdout.decode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="tesseract")
    parser.add_argument("--repeats", type=int, choices=range(1, 11), default=3, metavar="1..10")
    args = parser.parse_args()
    version = subprocess.run([args.binary, "--version"], check=True, capture_output=True,
                             text=True, timeout=5).stdout.splitlines()[0]
    languages = subprocess.run([args.binary, "--list-langs"], check=True, capture_output=True,
                               text=True, timeout=5).stdout.splitlines()[1:]
    if not {"eng", "hin"} <= set(languages):
        parser.error("Install Tesseract English and Hindi language data; no language silently falls back.")
    deck = fixtures()
    cases = []
    for fixture in deck:
        samples = []
        report = None
        for _ in range(args.repeats):
            started = perf_counter_ns()
            recognized = parse(run_ocr(args.binary, fixture.image, "eng+hin"))
            current = evaluate(fixture, recognized)
            samples.append(round((perf_counter_ns() - started) / 1e6, 2))
            if report is not None and current != report:
                raise RuntimeError(f"Repeated OCR results differ on {fixture.id}.")
            report = current
        report["latency_ms_samples"] = samples
        cases.append(report)
    checked = sum(x["fields_checked"] for x in cases)
    matched = sum(x["fields_matched"] for x in cases)
    print(json.dumps({
        "mode": "tesseract-plus-layout-rules", "ocr_engine": version, "languages": "eng+hin",
        "platform": platform.platform(), "python": platform.python_version(),
        "scope": "Calibrated synthetic-layout baseline, not BharatDoc live model or held-out accuracy.",
        "repeats_per_case": args.repeats,
        "provider_calls": 0, "provider_cost_usd": 0, "local_compute_cost_measured": False,
        "aggregate": {
            "fields_checked": checked, "fields_matched": matched,
            "fields_missing": sum(e["error"] == "missing" for x in cases for e in x["field_errors"].values()),
            "fields_wrong": sum(e["error"] == "wrong" for x in cases for e in x["field_errors"].values()),
            "expected_anomaly_code_occurrences": sum(len(x["expected_validator_codes"]) for x in cases),
            "missed_anomaly_code_occurrences": sum(len(x["missed_validator_codes"]) for x in cases),
            "extra_anomaly_code_occurrences": sum(len(x["extra_validator_codes"]) for x in cases),
            "median_local_ms": round(median(v for x in cases for v in x["latency_ms_samples"]), 2),
        }, "cases": cases,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

