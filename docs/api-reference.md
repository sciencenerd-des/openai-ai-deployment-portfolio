# API Reference

Run locally in mock mode:

```bash
USE_MOCK=1 uvicorn app.main:app --reload
```

Interactive docs are available at:

- http://localhost:8000/docs

## `GET /api/health`

Returns service status and current mode.

```bash
curl http://localhost:8000/api/health
```

Example response:

```json
{
  "status": "ok",
  "mode": "mock",
  "model": "gpt-4.1-mini"
}
```

## `POST /api/analyze`

Analyzes one uploaded document image and/or text snippet.

### Multipart form fields

| Field | Type | Required | Description |
|---|---|---:|---|
| `file` | file | no | Invoice/receipt image |
| `text` | string | no | OCR text or instruction |

Example with text:

```bash
curl -X POST http://localhost:8000/api/analyze \
  -F "text=GST invoice from Example Traders, total INR 1180 including CGST 90 and SGST 90"
```

Example with file:

```bash
curl -X POST http://localhost:8000/api/analyze \
  -F "file=@samples/example-invoice.png"
```

## `POST /api/analyze/batch`

Analyzes up to 25 text snippets.

```bash
curl -X POST http://localhost:8000/api/analyze/batch \
  -H "Content-Type: application/json" \
  -d '{"texts":["GST invoice total 1180", "Receipt with missing GSTIN"]}'
```

## `POST /api/analyze/batch-files`

Analyzes up to 10 uploaded files.

```bash
curl -X POST http://localhost:8000/api/analyze/batch-files \
  -F "files=@invoice-1.png" \
  -F "files=@invoice-2.png"
```

## `GET /api/reconcile/sample`

Returns a deterministic reconciliation sample.

```bash
curl http://localhost:8000/api/reconcile/sample
```

## `POST /api/reconcile`

Compares purchase-register lines with GSTR-2B lines and returns reconciliation status.

See the OpenAPI schema at `/docs` for the exact request model.

## Excel downloads

- `POST /api/export/invoice`: send the `AnalysisReport` JSON returned by
  `/api/analyze`. The workbook contains an invoice summary, line items, and audit findings.
- `POST /api/export/reconciliation`: send the `ReconReport` JSON returned by
  `/api/reconcile`. The workbook contains a summary, matches with both invoice
  references and tax deltas, and the input rows linked by match ID.
  Use `?sample=true` when passing the synthetic sample.

```bash
curl -fsS -F 'text=dirty invoice' http://localhost:8000/api/analyze |
  curl -fsS -H 'Content-Type: application/json' --data-binary @- \
    http://localhost:8000/api/export/invoice -o invoice.xlsx

curl -fsS http://localhost:8000/api/reconcile/sample |
  curl -fsS -H 'Content-Type: application/json' --data-binary @- \
    'http://localhost:8000/api/export/reconciliation?sample=true' -o reconciliation-sample.xlsx
```

Export posts only the report you are viewing to the same BharatDoc service.
It does not resend the original upload, rerun analysis, make model calls, or
save exports on the server. The response is marked `no-store`. Text fields
(including invoice numbers and GSTINs) stay text, with no executable formulas
or automatic hyperlinks; monetary amounts stay numeric. Bodies over 1 MiB
receive `413`; invalid reports, overlong cells, non-finite numbers, and reports
above 5,000 data rows per sheet receive `422`. The regular API POST rate limit
also applies. The workbook is for human review, not for filing or proof of ITC.

## `POST /api/followups`

Creates vendor follow-up email drafts from a reconciliation report.

## `POST /api/notices/triage`

Classifies a GST notice and drafts a reviewed response.

## `POST /api/prefile-check`

Compares GSTR-1 and GSTR-3B values before filing.

## Error handling

The API is designed to make failure modes inspectable:

- missing app UI returns a JSON hint
- validation issues are surfaced as audit flags
- mock mode can isolate app behavior from OpenAI/provider behavior
