"""Optional private, minimal audit summaries. Never stores uploaded documents."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .schemas import DocumentType, Severity

logger = logging.getLogger(__name__)
MAX_BODY_BYTES = 8192
MAX_PER_IDENTITY = 100
MAX_TOTAL = 1000
REPORT_ID = re.compile(r"[-_a-zA-Z0-9]{22}")
FindingCode = Literal[
    "gstin_invalid", "missing_supplier_gstin", "line_amount_mismatch",
    "subtotal_mismatch", "grand_total_mismatch", "mixed_tax_heads",
    "cgst_sgst_asymmetry", "gstin_cancelled", "gstin_unverified",
    "gstin_name_mismatch", "irn_mismatch",
]
Amount = Annotated[float, Field(ge=-10**12, le=10**12, allow_inf_nan=False)]


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: FindingCode
    severity: Severity


class Summary(BaseModel):
    """Only bounded, structured fields. No identifiers, documents or free text."""
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["live", "mock"]
    document_type: DocumentType
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None
    subtotal: Amount | None = None
    total_tax: Amount | None = None
    total: Amount | None = None
    findings: Annotated[list[Finding], Field(max_length=33)]


class SavedSummary(BaseModel):
    id: str
    saved_at: int
    expires_at: int
    summary: Summary


class HistoryFull(Exception):
    """The bounded store cannot accept another summary."""


class AuditHistory:
    def __init__(self, path: Path, retention_days: int, *, clock=time.time):
        self.path = path
        self.retention_days = retention_days
        self._clock = clock

    def initialize(self) -> None:
        """Accept only a private directory/file owned by this Linux service user."""
        path = self.path
        try:
            directory = path.parent
            info = directory.stat()
            if (
                not path.is_absolute() or directory != directory.resolve(strict=True)
                or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise ValueError
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise ValueError
        except (OSError, ValueError):
            raise RuntimeError("Audit history requires an absolute private DB path (owned 0700 directory, 0600 file).") from None

        with self._connect() as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS audit_summaries (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL,
                    saved_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                    summary TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS audit_owner ON audit_summaries(owner, saved_at)")
            db.execute("CREATE INDEX IF NOT EXISTS audit_expiry ON audit_summaries(expires_at)")
            # A shorter retention setting also shortens existing expiry dates.
            db.execute(
                "UPDATE audit_summaries SET expires_at = MIN(expires_at, saved_at + ?)",
                (self.retention_days * 86400,),
            )
            self._purge(db, int(self._clock()))

    @contextmanager
    def _connect(self):
        # mode=rw ensures a disappeared file cannot reappear with inherited umask.
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5.0)
        try:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA temp_store=MEMORY")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _purge(db, now: int):
        db.execute("DELETE FROM audit_summaries WHERE expires_at <= ?", (now,))

    def purge(self):
        with self._connect() as db:
            self._purge(db, int(self._clock()))

    def save(self, owner: str, summary: Summary) -> SavedSummary:
        now = int(self._clock())
        record = SavedSummary(
            id=secrets.token_urlsafe(16), saved_at=now,
            expires_at=now + self.retention_days * 86400, summary=summary,
        )
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._purge(db, now)
            count = db.execute("SELECT COUNT(*) FROM audit_summaries WHERE owner=?", (owner,)).fetchone()[0]
            total = db.execute("SELECT COUNT(*) FROM audit_summaries").fetchone()[0]
            if count >= MAX_PER_IDENTITY or total >= MAX_TOTAL:
                raise HistoryFull
            db.execute(
                "INSERT INTO audit_summaries VALUES (?, ?, ?, ?, ?)",
                (record.id, owner, record.saved_at, record.expires_at, summary.model_dump_json()),
            )
        return record

    def list(self, owner: str) -> list[SavedSummary]:
        now = int(self._clock())
        with self._connect() as db:
            rows = db.execute(
                """SELECT id, saved_at, expires_at, summary FROM audit_summaries
                   WHERE owner=? AND expires_at>? ORDER BY saved_at DESC, rowid DESC""", (owner, now),
            ).fetchall()
        return [
            SavedSummary(id=row[0], saved_at=row[1], expires_at=row[2], summary=Summary.model_validate_json(row[3]))
            for row in rows
        ]

    def delete(self, owner: str, report_id: str) -> bool:
        now = int(self._clock())
        with self._connect() as db:
            cursor = db.execute(
                "DELETE FROM audit_summaries WHERE owner=? AND id=? AND expires_at>?",
                (owner, report_id, now),
            )
            return cursor.rowcount == 1


def load_history(*, pilot_enabled: bool) -> AuditHistory | None:
    path = os.getenv("BDI_HISTORY_DB", "")
    if not path:
        return None
    if not pilot_enabled:
        raise RuntimeError("Audit history requires private pilot sign-in.")
    try:
        days = int(os.getenv("BDI_HISTORY_RETENTION_DAYS", "7"))
    except ValueError:
        days = 0
    if not 1 <= days <= 30:
        raise RuntimeError("BDI_HISTORY_RETENTION_DAYS must be between 1 and 30 days.")
    return AuditHistory(Path(path), days)


def history_lifespan(store: AuditHistory):
    async def sweep():
        while True:
            await asyncio.sleep(60)
            try:
                await run_in_threadpool(store.purge)
            except sqlite3.Error:
                logger.error("Could not purge expired audit summaries; check the private volume.")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await run_in_threadpool(store.initialize)
        task = asyncio.create_task(sweep())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return lifespan


def install_history(app: FastAPI, store: AuditHistory | None) -> None:
    if store is None:
        return

    def owner(request: Request) -> str:
        identity = getattr(request.state, "pilot_history_owner", None)
        if identity is None:
            # Never trust a caller-supplied username, even if middleware was misconfigured.
            raise HTTPException(401, "Sign in to the private pilot.")
        return identity

    @app.get("/api/history", response_model=list[SavedSummary])
    async def list_history(request: Request) -> list[SavedSummary]:
        return await run_in_threadpool(store.list, owner(request))

    @app.post("/api/history", response_model=SavedSummary, status_code=201)
    async def save_summary(request: Request) -> SavedSummary:
        identity = owner(request)
        body = bytearray()
        async for block in request.stream():
            if len(body) + len(block) > MAX_BODY_BYTES:
                raise HTTPException(413, "Audit summary is too large.")
            body.extend(block)
        try:
            summary = Summary.model_validate_json(body)
        except ValidationError:
            raise HTTPException(422, "Expected only a valid, structured audit summary.") from None
        try:
            return await run_in_threadpool(store.save, identity, summary)
        except HistoryFull:
            raise HTTPException(409, "History storage is full. Delete an older summary or wait for expiry.") from None

    @app.delete("/api/history/{report_id}", status_code=204)
    async def delete_summary(request: Request, report_id: str) -> Response:
        identity = owner(request)
        if not REPORT_ID.fullmatch(report_id) or not await run_in_threadpool(store.delete, identity, report_id):
            raise HTTPException(404, "Summary not found.")
        return Response(status_code=204)
