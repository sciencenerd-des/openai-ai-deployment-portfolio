"""Rehearse paid-pilot verification using built-in synthetic data only.

Not a Razorpay client or entitlement service. No network, files, keys or
customer-provided input. Status labels are simulation results, not receipts.
"""
from __future__ import annotations

import argparse


def rehearse(scenario: str) -> str:
    if scenario not in SCENARIOS:
        raise ValueError("Unknown synthetic scenario")
    expected = {"id": "plink_SIMULATION42", "reference_id": "bd-demo-001", "amount": 12500}
    payment = {"payment_id": "pay_SIMULATION42", "amount": 12500, "status": "captured"}
    link = {**expected, "currency": "INR", "amount_paid": 12500, "status": "paid",
            "accept_partial": False, "payments": [payment]}
    refunded_paise = 0  # Separately checked on the payment record in the Dashboard.
    dispute_open = False
    used_payments = set()

    if scenario == "unpaid":
        link.update(status="created", amount_paid=0, payments=[])
    elif scenario == "wrong-reference":
        link["reference_id"] = "bd-demo-002"
    elif scenario == "wrong-currency":
        link["currency"] = "USD"
    elif scenario == "partial":
        link.update(accept_partial=True, status="partially_paid", amount_paid=100)
        payment["amount"] = 100
    elif scenario == "wrong-amount":
        link.update(amount=10000, amount_paid=10000)
        payment["amount"] = 10000
    elif scenario in {"expired", "cancelled"}:
        link.update(status=scenario, amount_paid=0, payments=[])
    elif scenario == "authorized":
        payment["status"] = "authorized"
    elif scenario == "refunded":
        refunded_paise = 500
    elif scenario == "disputed":
        dispute_open = True
    elif scenario == "replay":
        used_payments.add(payment["payment_id"])

    if any(link[key] != value for key, value in expected.items()) or link["currency"] != "INR":
        return "hold: checkout details differ"
    if link["accept_partial"] or link["status"] != "paid" or link["amount_paid"] != expected["amount"]:
        return "hold: not fully paid"
    if len(link["payments"]) != 1 or payment["status"] != "captured" or payment["amount"] != expected["amount"]:
        return "hold: capture not confirmed"
    if refunded_paise or dispute_open:
        return "hold: refund or dispute"
    if payment["payment_id"] in used_payments:
        return "hold: payment already recorded"
    return "eligible for manual review"


SCENARIOS = ("paid", "unpaid", "wrong-reference", "wrong-currency", "partial", "wrong-amount",
             "expired", "cancelled", "authorized", "refunded", "disputed", "replay")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=SCENARIOS)
    result = rehearse(parser.parse_args().scenario)
    print(f"SYNTHETIC CHECK ONLY: {result}; no access granted.")
    return 1 if result.startswith("hold:") else 0


if __name__ == "__main__":
    raise SystemExit(main())
