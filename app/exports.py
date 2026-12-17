"""Build review workbooks from existing reports without rerunning analysis."""

from __future__ import annotations

from io import BytesIO
from math import isfinite

from xlsxwriter import Workbook

from .schemas import AnalysisReport, ReconReport

MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_EXPORT_BYTES = 1_048_576
MAX_REPORT_ROWS = 5_000
REVIEW_NOTE = "For human review only. Not a GST filing or official ITC determination."
MONEY_FIELDS = ("taxable_value", "igst", "cgst", "sgst", "cess")
MONEY_LABELS = ("Taxable value", "IGST", "CGST", "SGST", "Cess")
STATUSES = {
    "matched": "Matched",
    "in_register_not_2b": "Missing from GSTR-2B",
    "in_2b_not_register": "Missing from purchase register",
    "value_mismatch_rounding": "Rounding mismatch",
    "value_mismatch_material": "Material mismatch",
}


class ExportLimit(ValueError):
    """A report cannot be represented faithfully within the workbook limits."""


def _write_sheet(book, name, columns, rows, *, filter_rows=True, value_formats=None):
    sheet = book.add_worksheet(name)
    header = book.add_format({"bold": True, "bg_color": "#174D42", "font_color": "#FFFFFF"})
    money = book.add_format({"num_format": "#,##0.00;[Red](#,##0.00)"})
    percent = book.add_format({"num_format": "0.0%"})
    for col, (label, width, kind) in enumerate(columns):
        sheet.set_column(col, col, width)
        sheet.write_string(0, col, label, header)
    sheet.freeze_panes(1, 0)
    count = 0
    for count, row in enumerate(rows, start=1):
        if count > MAX_REPORT_ROWS:
            raise ExportLimit
        for col, value in enumerate(row):
            if value is None:
                continue
            if isinstance(value, str):
                # Explicit string type preserves identifiers and prevents automatic
                # formula/URL conversion even when the input begins with '='.
                value.encode("utf-8")
                if sheet.write_string(count, col, value) != 0:
                    raise ExportLimit
            elif isinstance(value, bool):
                sheet.write_boolean(count, col, value)
            else:
                if not isfinite(value):
                    raise ExportLimit
                kind = (value_formats or {}).get(row[0]) if col == 1 and value_formats else columns[col][2]
                sheet.write_number(count, col, value, {"money": money, "percent": percent}.get(kind))
    if filter_rows and count:
        sheet.autofilter(0, 0, count, len(columns) - 1)


def _book(output):
    return Workbook(output, {
        "in_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
    })


def invoice_xlsx(report: AnalysisReport) -> bytes:
    invoice = report.extracted
    tax = invoice.tax_breakup
    rows = [
        ("Source mode", report.mode), ("Review", REVIEW_NOTE),
        ("Audit result", "No errors flagged" if report.is_clean else "Errors flagged"),
        ("Anomaly count", len(report.anomalies)), ("Confidence (heuristic)", report.confidence),
        ("Document type", invoice.document_type),
        ("Invoice number", invoice.invoice_number), ("Invoice date (ISO)", invoice.invoice_date),
        ("Supplier name", invoice.supplier_name), ("Supplier GSTIN", invoice.supplier_gstin),
        ("Buyer name", invoice.buyer_name), ("Buyer GSTIN", invoice.buyer_gstin),
        ("Place of supply", invoice.place_of_supply), ("Language", invoice.detected_language),
        ("Currency", invoice.currency), ("Subtotal", invoice.subtotal),
        ("Total tax", invoice.total_tax), ("Grand total", invoice.grand_total),
        ("Taxable value", tax.taxable_value if tax else None),
        ("CGST", tax.cgst if tax else None), ("SGST", tax.sgst if tax else None),
        ("IGST", tax.igst if tax else None), ("Printed IRN", invoice.irn),
    ]
    output = BytesIO()
    with _book(output) as book:
        _write_sheet(book, "Invoice summary", [
            ("Field", 26, None), ("Value", 74, None),
        ], rows, filter_rows=False, value_formats={
            "Confidence (heuristic)": "percent",
            **{label: "money" for label in (
                "Subtotal", "Total tax", "Grand total", "Taxable value", "CGST", "SGST", "IGST",
            )},
        })
        _write_sheet(book, "Line items", [
            ("Description", 42, None), ("HSN / SAC", 16, None), ("Quantity", 13, None),
            ("Unit price", 18, "money"), ("Amount", 18, "money"),
        ], ((i.description, i.hsn_sac, i.quantity, i.unit_price, i.amount)
            for i in invoice.line_items))
        _write_sheet(book, "Audit findings", [
            ("Severity", 15, None), ("Code", 31, None), ("Field", 24, None), ("Message", 84, None),
        ], ((a.severity, a.code, a.field, a.message) for a in report.anomalies))
    return output.getvalue()


def _matches(report):
    for number, match in enumerate(report.matches, start=1):
        reg, two_b, itc = match.register_line, match.gstr2b_line, match.itc
        yield (
            number, STATUSES[match.status], reg.invoice_number if reg else None,
            two_b.invoice_number if two_b else None, (reg.supplier_gstin if reg else two_b.ctin if two_b else None),
            match.ims_action, itc.verdict if itc else None, itc.risk if itc else None,
            "\n".join(itc.reasons) if itc else None,
            *(match.deltas.get(key) for key in (*MONEY_FIELDS, "total_itc")),
        )


def _sources(report):
    for number, match in enumerate(report.matches, start=1):
        for side, line in (("Purchase register", match.register_line), ("GSTR-2B", match.gstr2b_line)):
            if line:
                yield (
                    number, side, line.invoice_number, line.invoice_date,
                    getattr(line, "supplier_gstin", None) or getattr(line, "ctin", None),
                    *(getattr(line, key) for key in MONEY_FIELDS),
                )


def reconciliation_xlsx(report: ReconReport, *, sample: bool = False) -> bytes:
    output = BytesIO()
    with _book(output) as book:
        _write_sheet(book, "Summary", [
            ("Field", 35, None), ("Value", 74, None),
        ], [
            ("Source", "Synthetic sample" if sample else "Supplied reconciliation report"),
            ("Period (YYYY-MM)", report.period), ("Currency", "INR"), ("Review", REVIEW_NOTE),
            ("Invoices", report.summary.get("total", len(report.matches))),
            ("Claimable ITC (INR)", report.summary.get("claimable_itc")),
            ("Deferred ITC (INR)", report.summary.get("deferred_itc")),
            ("Blocked ITC (INR)", report.summary.get("blocked_itc")),
            *((label, report.summary.get(key, 0)) for key, label in STATUSES.items()),
        ], filter_rows=False, value_formats={
            label: "money" for label in ("Claimable ITC (INR)", "Deferred ITC (INR)", "Blocked ITC (INR)")
        })
        _write_sheet(book, "Matches", [
            ("Match ID", 10, None), ("Status", 31, None), ("Register invoice", 22, None),
            ("GSTR-2B invoice", 22, None), ("Supplier GSTIN", 20, None), ("IMS action", 14, None),
            ("ITC verdict", 14, None), ("ITC risk", 12, "percent"), ("Reasons", 65, None),
            *((f"{label} delta", 20, "money") for label in (*MONEY_LABELS, "Total ITC")),
        ], _matches(report))
        _write_sheet(book, "Source rows", [
            ("Match ID", 10, None), ("Source", 22, None), ("Invoice number", 22, None),
            ("Invoice date (ISO)", 21, None), ("Supplier GSTIN", 20, None),
            *((label, 18, "money") for label in MONEY_LABELS),
        ], _sources(report))
    return output.getvalue()
