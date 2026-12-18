# BharatDoc: measure extraction separately from validation

## Problem and design

A GST reviewer needs to see what appeared on the page before deciding whether its arithmetic is consistent. A plausible-looking extraction can hide the exact discrepancy the reviewer is looking for. BharatDoc's design separates the two: an extractor returns typed fields, and deterministic Python checks the printed claims. This case study evaluates and exposes the boundary. It does not establish tax compliance or suitability for unattended decisions.

## What was measured

The [source revision](https://github.com/sciencenerd-des/openai-ai-deployment-portfolio/commit/14e24382d1b3e330e83b4e832fc3c122d604ce2a) contains five [synthetic, hash-pinned fixture images and labels](../evals/invoice_qa/cases.json): clean and skewed English invoices, one intentionally inconsistent invoice, a reduced-resolution grayscale receipt, and a Hindi invoice. Labels were specified before extraction and never supplied to the OCR parser. The fixture generator renders printed fields from the same manifest. A separate AI visual spot-check compared rendered images to labels; no blinded human labeling or external adjudication occurred. This is a development deck, not a held-out or representative sample.

The local baseline passes each image to **Tesseract 5.5.0, English + Hindi, PSM 6**, then applies simple layout-aware rules to the OCR text. It feeds those fields to the same deterministic BharatDoc validator. Neither file name, case ID, expected language nor expected values are available to the extractor. Calibration to the fixture's layout and labels is disclosed: the parser is not a general invoice classifier or model.

| Case | Matched / checked | Notable failure |
|---|---:|---|
| Clean two-line GST invoice | 21 / 24 | Header, supplier name, and ambiguous absent buyer GSTIN |
| Skewed inter-state invoice | 14 / 18 | Truncated supplier GSTIN produced false invalid-GSTIN flag |
| Inconsistent printed values | 16 / 19 | All four intended anomaly codes surfaced; metadata still incomplete |
| Small grayscale receipt | 6 / 17 | Missed the line item despite preserving the leading-zero invoice ID |
| Hindi invoice | 10 / 19 | Missed the line item/date; misread GSTIN produced false flag |
| **Total** | **67 / 97 (69.1%)** | **25 missing, 5 wrong** |

Four expected anomaly-code occurrences, all in one invoice: 4 surfaced, 0 missed, and 2 extra false positives on other invoices. This small sample **does not** imply a production false-negative rate or acceptable extraction accuracy. A negative control changes the knowingly incorrect printed total from ₹612 to the recalculated ₹590: it proves the grader marks the field wrong and reports the disappearing `grand_total_mismatch` as a missed anomaly. The oracle run (validator given labeled fields directly) agreed with all five independently specified anomaly-code sets. This distinguishes a validator defect against these labels from errors introduced at the extraction boundary.

The [raw result](../evals/invoice_qa/local-ocr-results.json) records every field error, per-case missed/extra code sets, and timing samples. Over 15 serial subprocess invocations (three per image, one OCR thread), wall time was **657.3 ms median** including subprocess startup, OCR, parsing, and scoring; not browser latency. The app's separate key-free multipart smoke returned 200 for all five images (3–11 ms, 6 ms median locally). That smoke uses canned mock data and is not OCR. Both offline runs made **0 provider requests, $0 provider charges**; local compute and labor cost were not measured. There are no measured OpenAI or Claude extraction results or prices for this run.

## Reproduce

From the repository root with Python 3.12+, Tesseract 5.5.0, and both English/Hindi language packs:

```sh
python -m pip install -r requirements-dev.txt
OMP_THREAD_LIMIT=1 python -m evals.run_local_ocr_baseline --repeats 3
python -m unittest discover -s tests -p 'test_local_ocr_baseline.py'
python -m evals.run_invoice_qa
```

Timing varies by host. Record `tesseract --version`, the language data checksums, and deliberately keep the language order fixed (see [Tesseract command-line reference](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html#using-multiple-languages)). This run used `eng.traineddata` SHA-256 `7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2` and [official 4.1.0 tessdata_fast Hindi](https://github.com/tesseract-ocr/tessdata_fast/blob/4.1.0/hin.traineddata) (`4c73ffc59d497c186b19d1e90f5d721d678ea6b2e277b719bee4e2af12271825`). No language assets are vendored here. No external services, hosted UI, customer records, or employer materials are needed.

## Next evidence, not yet collected

- **Models:** Run both approved multimodal configurations on the identical five hashes with the same scoring and validator rules. Label prompt differences; log model ID, model-reported billable usage, the dated price source, and wall time. Do not report this offline baseline as either model's accuracy. Paid runs require separate spend approval.
- **One consenting reviewer:** Invite a reviewer to a voluntary synthetic-only session. Use two matched but distinct decks with fresh IDs/values and equivalent anomaly types, to reduce recall. In the manual condition, use the same spreadsheet and time limit, without the tool; in the assisted condition, use BharatDoc, including time spent verifying and correcting its output. Randomize which condition goes first, keep labels and expected errors hidden, record task time and errors per condition, and ask explicit permission before quoting or publishing anything about the reviewer. Report the outcome as a single session, not a general productivity claim. No reviewer session has happened.
- **Personal contribution:** In a hiring conversation, link a design decision or debugging episode to commits or other evidence and state which parts the candidate actually did. The local OCR baseline, its negative controls and the report in this change were assembled with AI assistance. This document does not assign them, or the full project, to anyone as unaided individual work.

