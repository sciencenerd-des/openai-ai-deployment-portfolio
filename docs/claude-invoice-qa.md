# Claude comparison path: synthetic invoice QA

Run `python -m evals.run_claude_invoice_qa` with the existing developer requirements.
Default mode verifies the same five PNG hashes and manual anomaly labels as the
OpenAI runner. It calls no model, spends $0, and cannot report extraction accuracy.
`pytest tests/test_claude_invoice_qa.py -q` exercises the Messages wire contract,
shared scoring, a negative control, token accounting, and stop/retry safety with a
fake HTTP transport. A successful fake reply is not model evidence.

## Live only with explicit spend approval

Inject the dedicated `BDI_QA_ANTHROPIC_API_KEY` privately in a clean local QA
environment. Do not send keys in chat or use any customer, employer or real
invoice documents. Only the bundled pinned synthetic PNGs are accepted.
The runner never falls back to the deployment key, is disabled in CI, uses one
request per selected document, and does not retry. First run:

```sh
python -m evals.run_claude_invoice_qa --live --case intra-state --max-calls 1
```

Stop if the command or quality gate fails. Review the first result before the
second stage:

```sh
python -m evals.run_claude_invoice_qa --live --case inter-state --case incorrect-printed-values \
  --case receipt-no-gstin --case hindi --max-calls 4
```

One run of each stage permits five attempted calls, up to 1,024 output tokens
each. The operator must track repeat runs and apply account controls separately.
The hard limit is on calls/output tokens, not dollars. Upstream requests may be
billed even when a response is unusable or lost. No retention guarantees are
made. No HTTP body, credentials, or extracted field values are emitted in the
report.

## Comparison claims

Claude uses one tool-free Messages request with JSON-schema output, then the
same Pydantic document and deterministic validator, labels and scoring used by
the OpenAI runner. OpenAI's current reference uses the Agents SDK with an
optional GSTIN tool and an in-process API request. That is a **workflow**
comparison, not a controlled model-only benchmark. Do not compare the timing
as equivalent overhead: Claude timing starts at the request and includes parsing;
OpenAI timing includes its ASGI pipeline, tool turns and validations. Use the
same case split and report failures separately. No live Claude result has been
measured by this change.

Token costs are estimated for successful reported responses using Sonnet 4.6
standard rates ($3/1M input, $15/1M output); cache charges or failed calls are
not silently represented as zero. Recheck provider pricing before live use.
Five curated cases characterize failures; they do not establish general OCR
accuracy, expected production latency, or savings.

Official references: [Messages](https://platform.claude.com/docs/en/api/http/messages),
[Structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs),
and [Sonnet 4.6 specs and pricing](https://platform.claude.com/docs/en/models/sonnet-4-6/overview).
