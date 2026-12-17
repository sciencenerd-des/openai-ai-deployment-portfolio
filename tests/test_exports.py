"""Round-trip generated workbooks with an independent spreadsheet reader."""

from io import BytesIO
from zipfile import ZipFile

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.exports import MAX_EXPORT_BYTES, MIME_XLSX
from app.main import app


def read_download(response, filename):
    assert response.status_code == 200, response.text[:150]
    assert response.headers["content-type"] == MIME_XLSX
    assert response.headers["content-disposition"] == f'attachment; filename="{filename}"'
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    with ZipFile(BytesIO(response.content)) as package:
        assert package.testzip() is None
        assert not any("externalLinks" in name or "vbaProject" in name for name in package.namelist())
    return load_workbook(BytesIO(response.content))


def test_invoice_download_preserves_audit_and_untrusted_text():
    client = TestClient(app)
    report = client.post("/api/analyze", data={"text": "dirty invoice"}).json()
    invoice = report["extracted"]
    # Synthetic identifiers and text exercise native cell typing, not formulas.
    invoice["invoice_number"] = "0000123"
    invoice["supplier_name"] = "=1+1"
    invoice["buyer_name"] = "https://example.com/"
    invoice["line_items"][0].update(
        description="वस्तु & சேவை", hsn_sac="0012", quantity=2, unit_price=299.25, amount=-598.5
    )
    workbook = read_download(client.post("/api/export/invoice", json=report), "bharatdoc-invoice.xlsx")
    assert workbook.sheetnames == ["Invoice summary", "Line items", "Audit findings"]
    summary = {label.value: value for label, value in list(workbook["Invoice summary"].rows)[1:]}
    assert summary["Source mode"].value == "mock"
    assert summary["Audit result"].value == "Errors flagged"
    assert summary["Invoice number"].value == "0000123"
    assert summary["Supplier name"].value == "=1+1"
    assert summary["Supplier name"].data_type == "s"
    assert summary["Buyer name"].hyperlink is None
    assert summary["Grand total"].value == invoice["grand_total"]
    assert summary["Grand total"].data_type == "n"
    lines = workbook["Line items"]
    assert [cell.value for cell in lines[2]] == ["वस्तु & சேவை", "0012", 2, 299.25, -598.5]
    assert lines.auto_filter.ref == "A1:E2"
    assert lines.freeze_panes == "A2"
    assert [row[1] for row in list(workbook["Audit findings"].values)[1:]] == [
        a["code"] for a in report["anomalies"]
    ]


def test_reconciliation_download_preserves_both_sides_and_deltas():
    client = TestClient(app)
    report = client.get("/api/reconcile/sample").json()
    workbook = read_download(
        client.post("/api/export/reconciliation?sample=true", json=report),
        "bharatdoc-reconciliation-sample.xlsx",
    )
    assert workbook.sheetnames == ["Summary", "Matches", "Source rows"]
    summary = dict(list(workbook["Summary"].values)[1:])
    assert summary["Source"] == "Synthetic sample"
    assert summary["Period (YYYY-MM)"] == report["period"]
    assert summary["Claimable ITC (INR)"] == report["summary"]["claimable_itc"]
    assert workbook["Matches"].max_row == len(report["matches"]) + 1
    matches = list(workbook["Matches"].values)[1:]
    sources = list(workbook["Source rows"].values)[1:]
    for idx, match in enumerate(report["matches"], start=1):
        row = matches[idx - 1]
        assert row[0] == idx
        assert row[5] == match["ims_action"]
        assert row[6] == match["itc"]["verdict"]
        assert row[8] == "\n".join(match["itc"]["reasons"])
        assert row[-1] == match["deltas"].get("total_itc")
        assert {source[1]: source[2] for source in sources if source[0] == idx} == {
            label: match[key]["invoice_number"]
            for key, label in (("register_line", "Purchase register"), ("gstr2b_line", "GSTR-2B"))
            if match[key]
        }


def test_empty_reconciliation_and_invoice_sheets_have_headers():
    client = TestClient(app)
    report = client.post("/api/reconcile", json={"period": "2026-04", "purchase_register": [], "gstr2b": []}).json()
    workbook = read_download(
        client.post("/api/export/reconciliation", json=report), "bharatdoc-reconciliation.xlsx"
    )
    assert workbook["Matches"].max_row == workbook["Source rows"].max_row == 1
    invoice = read_download(
        client.post("/api/export/invoice", json={"mode": "mock", "extracted": {}}),
        "bharatdoc-invoice.xlsx",
    )
    assert invoice["Line items"].max_row == invoice["Audit findings"].max_row == 1


def test_export_rejects_bad_or_oversize_data_without_echoing_it():
    client = TestClient(app)
    secret = "PRIVATE-TEST-SENTINEL"
    invalid = client.post("/api/export/invoice", json={"extracted": secret})
    assert invalid.status_code == 422
    assert secret not in invalid.text
    # Stream without a Content-Length to test the actual byte limit.
    too_big = client.post("/api/export/invoice", content=iter([b" " * MAX_EXPORT_BYTES, b" "]))
    assert too_big.status_code == 413
    over_cell_limit = client.post(
        "/api/export/invoice", json={"mode": "mock", "extracted": {"invoice_number": "x" * 32768}},
    )
    assert over_cell_limit.status_code == 422
    nonfinite = client.post(
        "/api/export/invoice", content='{"mode":"mock","extracted":{"grand_total":1e400}}',
    )
    assert nonfinite.status_code == 422


def test_export_does_not_analyze_or_spend_model_budget(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Export must not trigger model work")

    monkeypatch.setattr("app.main._analyze_all", forbidden)
    monkeypatch.setattr("app.guards.reserve_live_calls", forbidden)
    client = TestClient(app)
    response = client.post("/api/export/invoice", json={"mode": "live", "extracted": {}})
    assert response.status_code == 200
