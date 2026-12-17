"""FastAPI surface for Bharat Doc Intelligence.

Endpoints
---------
GET  /              -> static single-page UI
GET  /api/health    -> {status, mode}
POST /api/analyze   -> multipart (file) and/or form field `text` -> AnalysisReport
GET  /api/reconcile/sample -> deterministic sample ReconReport
POST /api/reconcile -> JSON purchase register + GSTR-2B lines -> ReconReport
POST /api/export/invoice -> XLSX from an existing AnalysisReport
POST /api/export/reconciliation -> XLSX from an existing ReconReport
POST /api/followups -> draft supplier follow-up emails from a ReconReport
POST /api/notices/triage -> classify a notice and draft a reviewed reply
POST /api/prefile-check -> compare GSTR-1 and GSTR-3B values
POST /api/analyze/batch -> analyze up to 25 text snippets
POST /api/analyze/batch-files -> analyze up to 10 uploaded files
"""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError

from . import guards
from .audit_history import history_lifespan, install_history, load_history
from .config import settings
from .compliance import check_prefile_mismatch, draft_vendor_followups, triage_notice
from .exports import ExportLimit, MAX_EXPORT_BYTES, MIME_XLSX, invoice_xlsx, reconciliation_xlsx
from .pipeline import analyze
from .pilot_access import install_pilot_access, load_pilot_config
from .reconciliation import reconcile, sample_reconciliation_report
from .schemas import (
    AnalysisReport,
    BatchAnalyzeRequest,
    DraftEmail,
    NoticeTriageRequest,
    NoticeTriageResult,
    PrefileCheckRequest,
    PrefileCheckResult,
    ReconcileRequest,
    ReconReport,
)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
PILOT_CONFIG = load_pilot_config()
AUDIT_HISTORY = load_history(pilot_enabled=PILOT_CONFIG is not None)

app = FastAPI(
    title="Bharat Doc Intelligence",
    lifespan=history_lifespan(AUDIT_HISTORY) if AUDIT_HISTORY else None,
    version="0.1.0",
    description="Multimodal GST-document understanding for Indian SMBs, "
                "built on the OpenAI Agents SDK + Responses API.",
)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    if request.method == "POST" and request.url.path.startswith("/api/"):
        retry_after = guards.request_limiter.hit(guards.client_key(request))
        if retry_after is not None:
            return JSONResponse(
                {"detail": "Too many requests. Please wait a minute and try again."},
                status_code=429,
                headers={"Retry-After": str(int(retry_after))},
            )
    return await call_next(request)


# Install after the general API limiter, so auth runs before protected API processing.
install_pilot_access(app, WEB_DIR, PILOT_CONFIG)
install_history(app, AUDIT_HISTORY)


@app.exception_handler(guards.LiveBudgetExceeded)
async def live_budget_handler(request: Request, exc: guards.LiveBudgetExceeded) -> JSONResponse:
    return JSONResponse(
        {"detail": "The daily limit for live analysis has been reached. Try again tomorrow."},
        status_code=429,
    )


def _analyze_all(documents: list[dict]) -> list[AnalysisReport]:
    """Analyse documents after reserving the request's whole live-model allowance.

    The reservation is refused before any model work starts if the daily budget
    cannot cover every document, so a rejected request never spends credit.
    Runs synchronously: async endpoints call it in a worker thread, because live
    extraction drives the agent with ``asyncio.run``, which cannot run inside the
    server's event loop.
    """
    reservation = nullcontext() if settings.use_mock else guards.reserve_live_calls(len(documents))
    with reservation:
        return [analyze(**document) for document in documents]


@app.get("/api/health")
def health() -> dict:
    status = {"status": "ok", "mode": settings.mode, "model": settings.model}
    if PILOT_CONFIG is not None:
        status["pilot_auth"] = True
    if AUDIT_HISTORY is not None:
        status["history_retention_days"] = AUDIT_HISTORY.retention_days
    return status


@app.post("/api/analyze", response_model=AnalysisReport)
async def analyze_endpoint(
    file: UploadFile | None = File(default=None),
    text: str | None = Form(default=None),
) -> AnalysisReport:
    guards.check_text(text)
    image_bytes, mime = (None, "image/png")
    if file is not None:
        image_bytes, mime = await guards.read_image(file)
    reports = await run_in_threadpool(
        _analyze_all, [{"image_bytes": image_bytes, "text": text, "mime": mime}]
    )
    return reports[0]


@app.get("/api/reconcile/sample", response_model=ReconReport)
def reconcile_sample_endpoint() -> ReconReport:
    return sample_reconciliation_report()


@app.post("/api/reconcile", response_model=ReconReport)
def reconcile_endpoint(payload: ReconcileRequest) -> ReconReport:
    return reconcile(
        period=payload.period,
        purchase_register=payload.purchase_register,
        gstr2b=payload.gstr2b,
    )


async def _export_body(request: Request, model: type[AnalysisReport] | type[ReconReport]):
    # Stream to enforce the cap before buffering/validating; Content-Length is
    # not necessary and cannot bypass the limit. Don't echo rejected invoice data.
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_EXPORT_BYTES:
            raise HTTPException(413, "Report exceeds the 1 MiB Excel export limit.")
        body.extend(chunk)
    try:
        return model.model_validate_json(body, strict=True)
    except ValidationError:
        raise HTTPException(422, "Expected a valid report JSON body.") from None


def _export_response(writer, report, filename, **options) -> Response:
    try:
        content = writer(report, **options)
    except (ExportLimit, UnicodeEncodeError):
        raise HTTPException(422, "Report has too many rows or values Excel cannot represent.") from None
    return Response(content, media_type=MIME_XLSX, headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@app.post("/api/export/invoice", response_class=Response)
async def export_invoice_endpoint(request: Request) -> Response:
    report = await _export_body(request, AnalysisReport)
    return await run_in_threadpool(_export_response, invoice_xlsx, report, "bharatdoc-invoice.xlsx")


@app.post("/api/export/reconciliation", response_class=Response)
async def export_recon_endpoint(request: Request, sample: bool = False) -> Response:
    report = await _export_body(request, ReconReport)
    filename = "bharatdoc-reconciliation-sample.xlsx" if sample else "bharatdoc-reconciliation.xlsx"
    return await run_in_threadpool(_export_response, reconciliation_xlsx, report, filename, sample=sample)


@app.post("/api/followups", response_model=list[DraftEmail])
def followups_endpoint(report: ReconReport) -> list[DraftEmail]:
    return draft_vendor_followups(report)


@app.post("/api/notices/triage", response_model=NoticeTriageResult)
def notice_triage_endpoint(payload: NoticeTriageRequest) -> NoticeTriageResult:
    return triage_notice(payload.text, payload.period)


@app.post("/api/prefile-check", response_model=PrefileCheckResult)
def prefile_check_endpoint(payload: PrefileCheckRequest) -> PrefileCheckResult:
    return check_prefile_mismatch(
        period=payload.period,
        gstr1_taxable_value=payload.gstr1_taxable_value,
        gstr1_tax=payload.gstr1_tax,
        gstr3b_taxable_value=payload.gstr3b_taxable_value,
        gstr3b_tax=payload.gstr3b_tax,
    )


@app.post("/api/analyze/batch", response_model=list[AnalysisReport])
def batch_analyze_endpoint(payload: BatchAnalyzeRequest) -> list[AnalysisReport]:
    for text in payload.texts:
        guards.check_text(text)
    return _analyze_all([{"text": text} for text in payload.texts])


@app.post("/api/analyze/batch-files", response_model=list[AnalysisReport])
async def batch_analyze_files_endpoint(
    files: list[UploadFile] = File(...),
) -> list[AnalysisReport]:
    images = [await guards.read_image(file) for file in files[:10]]
    return await run_in_threadpool(
        _analyze_all, [{"image_bytes": data, "mime": mime} for data, mime in images]
    )


@app.get("/", response_model=None)
def index() -> FileResponse | JSONResponse:
    index_html = WEB_DIR / "index.html"
    if index_html.exists():
        return FileResponse(index_html)
    return JSONResponse({"detail": "UI not found", "try": "/api/health"})
