# Private invoice-image QA

The five original synthetic PNGs exercise the app's real multipart
`/api/analyze` handler in-process without listening on a network port. They
cover a two-line intra-state invoice, a skewed inter-state invoice, deliberately
wrong printed amounts and checksum, a low-resolution receipt with a
leading-zero ID and absent GSTIN, and a Hindi invoice with shaped Devanagari
text. All trading names and identifiers are fictional, not registry-verified,
and the images are marked as non-tax documents. The [fixture manifest](../evals/invoice_qa/cases.json)
contains labelled values, expected validator codes, and image hashes. No
production, employer, or customer records were used.

## Offline (default)

```bash
python -m pip install -r requirements-dev.txt
python -m evals.run_invoice_qa
```

This verifies the app accepts each fixture and the deterministic validator
still flags defects on the labelled inputs. The mock extractor returns canned
data, so this prints no OCR score and makes no provider calls. Run in a fresh
local shell, without inherited pilot server settings.

## Paid synthetic smoke (explicit opt-in only)

After spend approval, use a dedicated OpenAI project key with external spend
controls. Inject it privately as `BDI_QA_OPENAI_API_KEY` via a secret manager,
not in Git, command arguments, or logs. Install both requirements files in a
private virtual environment and unset `USE_MOCK`. Start with one document:

```bash
python -m evals.run_invoice_qa --live --model gpt-6-luna --case intra-state --max-calls 4
```

Stop if the command exits nonzero or the JSON reports
`synthetic_quality_gate_passed: false`. Read the case breakdown and review
anomaly codes before approving further requests. Only after the single-fixture
gate passes, use these **four other fixtures**, never a fresh 20-call run:

```bash
python -m evals.run_invoice_qa --live --model gpt-6-luna \
  --case inter-state --case incorrect-printed-values \
  --case receipt-no-gstin --case hindi --max-calls 16
```

The CLI rejects all five fixtures in one live run. It does not track prior
runs; the operator must stop after a failed first stage. One run of each stage allows at most 4 + 16 = 20 model calls, with no
automatic retries or fallback model. Each response is limited to 1,024 output
tokens (20,480 maximum across both stages); input image and prompt usage is
separately billed. This is not a dollar cap. Check the [Luna model page](https://developers.openai.com/api/docs/models/gpt-6-luna)
and apply project spend controls independently. CI refuses live mode and the
local run disables SDK tracing and sends `store: false`. Synthetic images go to
OpenAI's Responses API; this does not imply zero provider retention. Output
lists fields and counts, not raw extracted values. No hosted service settings
change. The optional SDK test in `tests/test_invoice_qa.py` fakes HTTP locally;
it verifies the request/response wiring and cost limit, not real OCR.

## Interpret and extend

Live scores compare exact NFC/whitespace-normalized strings, numbers within
half a paisa, and absent fields against null. Identifiers remain case-sensitive
and retain leading zeros. Line items are compared in order, with a count check.
Failed HTTP responses count as missed checks. Any missing or incorrect scored
field, missing expected anomaly, or unexpected deterministic validator anomaly
gives a nonzero exit, even when the API responds with HTTP 200. Extra
registry and IRN annotations are separate from expected deterministic anomalies.
Five synthetic fixtures are not an accuracy or compliance claim.

Before a customer pilot, obtain authorization for a representative held-out
corpus, label it independently, set critical-field thresholds, and have a
qualified reviewer inspect extraction and validator errors. Confirm
authorization, provider handling, retention, access controls, and a private
staging environment before processing any customer invoice. No paid or real
invoice evaluation was performed when adding this suite.

To regenerate fictional fixtures only, use Pillow with libraqm and Noto Sans
and Noto Sans Devanagari in `/usr/share/fonts/truetype/noto` on Linux, then run
`python scripts/generate_qa_invoices.py`. Review rendered changes and hashes
before committing. No fonts are vendored. Do not add private invoices to the
repo or extend this runner to upload arbitrary paths.
