from unittest import TestCase

from evals.run_invoice_qa import fixtures, truth_document
from evals.run_local_ocr_baseline import evaluate, parse


class TestLocalOcrBaseline(TestCase):
    def test_parser_transcribes_instead_of_recalculating(self):
        raw = """GST TAX INVOICE
Supplier
Synthetic Supplier Date: 22/03/2026
Invoice no.: 000083
Supplier GSTIN: 29ZZZZZ0199Z1ZA
Gauge adapter 9031 2 250.00 520.00
Subtotal INR 500.00
Total tax INR 90.00
Grand total INR 612.00"""
        actual = parse(raw)
        self.assertEqual(actual["grand_total"], 612)
        self.assertEqual(actual["line_items"][0]["amount"], 520)
        self.assertEqual(actual["invoice_number"], "000083")
        self.assertEqual(actual["invoice_date"], "2026-03-22")
        self.assertIsNone(actual["buyer_gstin"])

    def test_parser_does_not_supply_money_that_was_not_seen(self):
        reported = parse("GST TAX INVOICE\nSubtotal INR 500.00\nTotal tax INR 90.00")
        self.assertNotIn("grand_total", reported)

    def test_oracle_matches_independently_specified_anomaly_labels(self):
        for item in fixtures():
            with self.subTest(case=item.id):
                report = evaluate(item, truth_document(item.spec).model_dump())
                self.assertEqual(report["field_errors"], {})
                self.assertEqual(report["oracle_missed_validator_codes"], [])
                self.assertEqual(report["oracle_extra_validator_codes"], [])

    def test_negative_control_catches_repair_that_would_hide_mismatch(self):
        item = next(f for f in fixtures() if f.id == "incorrect-printed-values")
        altered = truth_document(item.spec).model_dump()
        altered["grand_total"] = 590
        report = evaluate(item, altered)
        self.assertEqual(report["field_errors"]["grand_total"],
                         {"expected": 612, "observed": 590, "error": "wrong"})
        self.assertEqual(report["missed_validator_codes"], ["grand_total_mismatch"])

