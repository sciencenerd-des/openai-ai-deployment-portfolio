"""Abuse limits for the public API.

When the service runs in live mode, every analysis call spends the owner's
OpenAI credit, and the API has no sign-in. These guards keep a public deploy
from being used to run up that bill:

* a per-client request limit on every ``POST /api/*`` call (sliding window),
* a global daily cap on live model calls, shared by all clients. Every model
  invocation counts, including the extra turns an agent takes after a tool
  call, and a request reserves its whole worst-case allowance before any
  model work starts, so a refused request never spends credit,
* an upload size limit and an image type allowlist,
* a length limit on free text sent for analysis.

All limits are in memory and per process, which suits the single free Render
instance this project deploys to. Each one can be tuned with an environment
variable; set a limit to ``0`` to switch it off.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterator

from fastapi import HTTPException, Request, UploadFile


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


REQUESTS_PER_MINUTE = _env_int("BDI_RATE_LIMIT_PER_MINUTE", 30)
LIVE_CALLS_PER_DAY = _env_int("BDI_LIVE_CALLS_PER_DAY", 200)
# The Agents SDK's own turn limit when a run is given no lower one.
SDK_DEFAULT_MAX_TURNS = 10


def model_calls_limit(configured: int) -> int:
    """Model invocations (agent turns) one document extraction may use.

    ``0`` switches this app's per-document cap off, like the other limits. The
    run then stops at the Agents SDK's own default of 10 turns, and that is
    what each document reserves from the daily budget, so the daily cap still
    holds.
    """
    return configured if configured > 0 else SDK_DEFAULT_MAX_TURNS


MODEL_CALLS_PER_EXTRACTION = model_calls_limit(_env_int("BDI_MAX_MODEL_TURNS", 4))
MAX_UPLOAD_BYTES = _env_int("BDI_MAX_UPLOAD_BYTES", 5 * 1024 * 1024)
MAX_TEXT_CHARS = _env_int("BDI_MAX_TEXT_CHARS", 20_000)
# Only trust X-Forwarded-For when the app sits behind a proxy you control.
TRUST_PROXY_HEADERS = os.getenv("BDI_TRUST_PROXY_HEADERS", "").lower() in {"1", "true", "yes"}

ALLOWED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


class RateLimiter:
    """Sliding-window limit of ``limit`` hits per ``window`` seconds per key."""

    def __init__(self, limit: int, window: float = 60.0, max_keys: int = 10_000) -> None:
        self.limit = limit
        self.window = window
        self.max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, now: float | None = None) -> float | None:
        """Record a hit. Return None if allowed, else seconds until retry."""
        if self.limit <= 0:
            return None
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._hits) >= self.max_keys and key not in self._hits:
                self._evict(now)
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return max(1.0, self.window - (now - hits[0]))
            hits.append(now)
            return None

    def _evict(self, now: float) -> None:
        stale = [k for k, q in self._hits.items() if not q or now - q[-1] >= self.window]
        for k in stale:
            del self._hits[k]
        if len(self._hits) >= self.max_keys:
            # Still full: drop the oldest-touched half rather than grow forever.
            for k in sorted(self._hits, key=lambda k: self._hits[k][-1])[: self.max_keys // 2]:
                del self._hits[k]


class DailyBudget:
    """Global count of live model calls, reset at midnight UTC."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._day = ""
        self._used = 0
        self._lock = threading.Lock()

    @property
    def used(self) -> int:
        return self._used

    def reserve(self, n: int) -> str | None:
        """Atomically reserve ``n`` calls. Return the day key, or None if refused."""
        today = datetime.now(timezone.utc).date().isoformat()
        if self.limit <= 0:
            return today
        with self._lock:
            if today != self._day:
                self._day, self._used = today, 0
            if self._used + n > self.limit:
                return None
            self._used += n
            return today

    def release(self, n: int, day: str) -> None:
        """Hand back unused calls reserved on ``day`` (ignored after midnight)."""
        if self.limit <= 0 or n <= 0:
            return
        with self._lock:
            if day == self._day:
                self._used = max(0, self._used - n)

    def consume(self, n: int = 1) -> bool:
        return self.reserve(n) is not None


request_limiter = RateLimiter(REQUESTS_PER_MINUTE)
live_budget = DailyBudget(LIVE_CALLS_PER_DAY)


class LiveBudgetExceeded(Exception):
    """Raised when the daily live-call cap cannot cover a request."""


@dataclass
class LiveReservation:
    """Model calls set aside from the daily budget for one API request."""

    calls: int
    day: str

    def take(self, n: int) -> None:
        if n > self.calls:
            raise LiveBudgetExceeded()
        self.calls -= n

    def give_back(self, n: int) -> None:
        self.calls += max(0, n)


@dataclass
class ExtractionAllowance:
    """Model calls one extraction may make; ``used`` is what it actually made."""

    max_calls: int
    used: int


_current_reservation: ContextVar[LiveReservation | None] = ContextVar(
    "bdi_live_reservation", default=None
)


@contextmanager
def reserve_live_calls(documents: int) -> Iterator[LiveReservation]:
    """Reserve the worst-case model calls for ``documents`` extractions up front.

    The whole reservation is refused (LiveBudgetExceeded) before any model work
    starts if the remaining daily budget cannot cover it. Calls the request did
    not use go back to the budget when it finishes.
    """
    calls = max(0, documents) * MODEL_CALLS_PER_EXTRACTION
    day = live_budget.reserve(calls)
    if day is None:
        raise LiveBudgetExceeded()
    reservation = LiveReservation(calls=calls, day=day)
    token = _current_reservation.set(reservation)
    try:
        yield reservation
    finally:
        _current_reservation.reset(token)
        live_budget.release(reservation.calls, day)


@contextmanager
def extraction_allowance() -> Iterator[ExtractionAllowance]:
    """Draw one extraction's model-call allowance from the request's reservation.

    Outside a request reservation (tests, evals, scripts) it reserves for a
    single document itself. The caller sets ``allowance.used`` to the number of
    model calls actually made; if the extraction fails, the full allowance is
    counted as spent, since some calls may already have been billed.
    """
    reservation = _current_reservation.get()
    if reservation is None:
        with reserve_live_calls(1):
            with extraction_allowance() as allowance:
                yield allowance
        return
    n = MODEL_CALLS_PER_EXTRACTION
    reservation.take(n)
    allowance = ExtractionAllowance(max_calls=n, used=n)
    try:
        yield allowance
    finally:
        reservation.give_back(n - min(max(allowance.used, 0), n))


def client_key(request: Request) -> str:
    if TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("x-forwarded-for", "")
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if hops:
            # The right-most entry was added by the nearest (trusted) proxy;
            # entries to its left can be forged by the client.
            return hops[-1]
    return request.client.host if request.client else "unknown"


def check_text(text: str | None) -> None:
    if text is not None and MAX_TEXT_CHARS and len(text) > MAX_TEXT_CHARS:
        raise HTTPException(413, f"Text is longer than {MAX_TEXT_CHARS} characters.")


async def read_image(file: UploadFile) -> tuple[bytes, str]:
    """Read an uploaded image with a size cap and a type allowlist."""
    mime = (file.content_type or "").split(";")[0].strip().lower() or "image/png"
    if mime not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(415, "Upload a PNG, JPEG, WebP or GIF image.")
    if MAX_UPLOAD_BYTES:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"File is larger than {MAX_UPLOAD_BYTES} bytes.")
    else:
        data = await file.read()
    return data, mime
