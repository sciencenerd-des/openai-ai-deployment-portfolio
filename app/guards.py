"""Abuse limits for the public API.

When the service runs in live mode, every analysis call spends the owner's
OpenAI credit, and the API has no sign-in. These guards keep a public deploy
from being used to run up that bill:

* a per-client request limit on every ``POST /api/*`` call (sliding window),
* a global daily cap on live model calls, shared by all clients,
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
from datetime import datetime, timezone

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

    def consume(self, n: int = 1) -> bool:
        if self.limit <= 0:
            return True
        today = datetime.now(timezone.utc).date().isoformat()
        with self._lock:
            if today != self._day:
                self._day, self._used = today, 0
            if self._used + n > self.limit:
                return False
            self._used += n
            return True


request_limiter = RateLimiter(REQUESTS_PER_MINUTE)
live_budget = DailyBudget(LIVE_CALLS_PER_DAY)


class LiveBudgetExceeded(Exception):
    """Raised when the daily live-call cap is used up."""


def consume_live_call() -> None:
    if not live_budget.consume():
        raise LiveBudgetExceeded()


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
