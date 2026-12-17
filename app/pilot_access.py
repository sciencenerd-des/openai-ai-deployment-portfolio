"""Operator-provisioned, single-instance access for a private pilot."""

from __future__ import annotations

import asyncio
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .guards import RateLimiter, client_key

COOKIE_NAME = "__Host-bharatdoc-pilot"
SESSION_TTL = 8 * 60 * 60
IDLE_TTL = 30 * 60
MAX_SESSIONS = 100
MAX_LOGIN_BODY = 4096
USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,63}")
TOKEN = re.compile(r"[0-9A-Za-z_-]{43}")
SALT_HEX = re.compile(r"[0-9a-f]{32}")
HASH_HEX = re.compile(r"[0-9a-f]{64}")
PUBLIC = {("GET", "/"), ("HEAD", "/")}  # Navigations get a redirect rather than API JSON.
PUBLIC_READS = {"/privacy", "/signin", "/api/health"}
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


@dataclass(frozen=True, repr=False)
class Credential:
    salt: bytes
    digest: bytes

    @classmethod
    def parse(cls, raw: str) -> Credential:
        if not isinstance(raw, str):
            raise ValueError
        salt, _, digest = raw.partition(":")
        if not SALT_HEX.fullmatch(salt) or not HASH_HEX.fullmatch(digest):
            raise ValueError
        return cls(bytes.fromhex(salt), bytes.fromhex(digest))

    @classmethod
    def for_password(cls, password: str) -> Credential:
        salt = secrets.token_bytes(16)
        return cls(salt, _password_digest(password, salt))

    def history_owner(self, username: str) -> str:
        # A newly provisioned hash cannot inherit any previous account's data.
        return hashlib.sha256(b"bharatdoc-history-v1\0" + username.encode("ascii") + self.salt + self.digest).hexdigest()

    def matches(self, password: str) -> bool:
        return hmac.compare_digest(self.digest, _password_digest(password, self.salt))


def _password_digest(password: str, salt: bytes) -> bytes:
    # scrypt's 32 MiB, p=3 OWASP configuration. Verification concurrency is capped separately.
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=32,
    )


@dataclass(frozen=True, repr=False)
class PilotConfig:
    origin: str
    users: dict[str, Credential]


def load_pilot_config() -> PilotConfig | None:
    flag = os.getenv("BDI_PILOT_AUTH", "").strip().lower()
    if flag in {"", "0", "false", "no"}:
        return None
    if flag not in {"1", "true", "yes"}:
        raise RuntimeError("BDI_PILOT_AUTH must be 1 or 0.")
    origin = os.getenv("BDI_PILOT_ORIGIN", "")
    try:
        url = urlsplit(origin)
        if (
            not url.hostname or not url.netloc or url.username is not None
            or not re.fullmatch(r"https://[a-z0-9.\-]+(?::[0-9]+)?", origin)
            or url.port == 443 or url.port == 0
        ):
            raise ValueError
    except ValueError:
        raise RuntimeError("BDI_PILOT_ORIGIN must be the exact HTTPS origin, with no trailing slash.") from None

    raw_users = os.getenv("BDI_PILOT_USERS_JSON", "")
    try:
        users = json.loads(raw_users)
        if not isinstance(users, dict) or not 1 <= len(users) <= 50:
            raise ValueError
        if not all(USERNAME.fullmatch(key) for key in users):
            raise ValueError
        return PilotConfig(origin, {key: Credential.parse(value) for key, value in users.items()})
    except ValueError:
        raise RuntimeError("Set BDI_PILOT_USERS_JSON to a 1–50 user JSON object of generated hashes.") from None


@dataclass
class Session:
    user: str
    created: float
    last_seen: float

    def expired(self, now: float) -> bool:
        return now - self.created >= SESSION_TTL or now - self.last_seen >= IDLE_TTL


class Sessions:
    """Single-worker, ephemeral sessions. Methods contain no async suspension points."""

    def __init__(self):
        self._records: dict[bytes, Session] = {}

    @staticmethod
    def _key(token: str) -> bytes | None:
        return hashlib.sha256(token.encode("ascii")).digest() if TOKEN.fullmatch(token) else None

    def new(self, user: str, now: float) -> str:
        self._records = {key: val for key, val in self._records.items() if not val.expired(now)}
        if len(self._records) >= MAX_SESSIONS:
            del self._records[min(self._records, key=lambda key: self._records[key].last_seen)]
        token = secrets.token_urlsafe(32)
        self._records[self._key(token)] = Session(user, now, now)
        return token

    def get(self, token: str, now: float, *, touch: bool = True) -> Session | None:
        key = self._key(token)
        record = self._records.get(key)
        if record is not None:
            if record.expired(now):
                del self._records[key]
                return None
            if touch:
                record.last_seen = now
        return record

    def drop(self, token: str):
        self._records.pop(self._key(token), None)


def install_pilot_access(app: FastAPI, web_dir: Path, config: PilotConfig | None):
    """Always publish a privacy notice; gate the full workbench only when opted in."""

    @app.get("/privacy", response_class=HTMLResponse, include_in_schema=False)
    async def privacy():
        return HTMLResponse((web_dir / "privacy.html").read_text(encoding="utf-8"), headers=PAGE_HEADERS)

    if config is None:
        return

    sessions = Sessions()
    per_client = RateLimiter(limit=8, window=300, max_keys=1024)
    overall = RateLimiter(limit=30, window=300, max_keys=2)
    verify_slots = asyncio.Semaphore(2)
    # An unknown username takes the same password derivation path.
    dummy = Credential(secrets.token_bytes(16), secrets.token_bytes(32))

    def signin_page(message="", status=200, headers=None):
        source = (web_dir / "signin.html").read_text(encoding="utf-8")
        return HTMLResponse(source.replace("<!-- SIGNIN_ERROR -->", message), status, {
            # A no-referrer policy strips Origin from browser form navigations.
            # Same-origin keeps the POST origin while still suppressing cross-site referrers.
            **PAGE_HEADERS, "Referrer-Policy": "same-origin", **(headers or {}),
        })

    @app.middleware("http")
    async def pilot_middleware(request: Request, call_next):
        path, method = request.url.path, request.method
        token = request.cookies.get(COOKIE_NAME, "")
        safe = method in {"GET", "HEAD"}
        auth_write = method == "POST" and path == "/signin"
        now = monotonic()
        session = sessions.get(token, now, touch=False)
        if not safe and (auth_write or session) and request.headers.get("origin") != config.origin:
            response = JSONResponse({"detail": "Request must come from this pilot site."}, 403)
        elif (safe and path in PUBLIC_READS) or auth_write or session:
            if session is not None:
                session.last_seen = now
                request.state.pilot_history_owner = config.users[session.user].history_owner(session.user)
            response = await call_next(request)
        elif (method, path) in PUBLIC:
            response = RedirectResponse("/signin", status_code=303)
        else:
            response = JSONResponse(
                {"detail": "Sign in to the private pilot."}, 401, headers={"X-BharatDoc-Pilot": "signin"}
            )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex"
        return response

    @app.get("/signin", response_class=HTMLResponse, include_in_schema=False)
    async def signin(request: Request):
        if sessions.get(request.cookies.get(COOKIE_NAME, ""), monotonic()):
            return RedirectResponse("/", status_code=303)
        return signin_page()

    @app.post("/signin", include_in_schema=False)
    async def create_session(request: Request):
        retry = per_client.hit(client_key(request))
        if retry is None:
            retry = overall.hit("pilot-signin")
        if retry is not None:
            return signin_page(
                '<p class="notice" role="alert">Too many attempts. Please wait and try again.</p>',
                429, {"Retry-After": str(int(retry) + 1)},
            )
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != (
            "application/x-www-form-urlencoded"
        ):
            return JSONResponse({"detail": "Expected a sign-in form."}, 415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_LOGIN_BODY:
                return JSONResponse({"detail": "Sign-in form is too large."}, 413)
            body.extend(chunk)
        try:
            fields = parse_qs(
                body.decode("ascii"), errors="strict", strict_parsing=True,
                keep_blank_values=True, max_num_fields=2,
            )
            (user,), (password,) = fields["username"], fields["password"]
            user = user.strip().lower()
            if not USERNAME.fullmatch(user) or not 1 <= len(password.encode("utf-8")) <= 512:
                raise ValueError
        except (ValueError, KeyError):
            return signin_page('<p class="notice" role="alert">Check your username and password.</p>', 401)

        credential = config.users.get(user)
        async with verify_slots:
            correct = await run_in_threadpool((credential or dummy).matches, password)
        if credential is None or not correct:
            return signin_page('<p class="notice" role="alert">Check your username and password.</p>', 401)

        sessions.drop(request.cookies.get(COOKIE_NAME, ""))
        token = sessions.new(user, monotonic())
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE_NAME, token, max_age=SESSION_TTL, httponly=True, secure=True, samesite="strict",
        )
        return response

    @app.post("/signout", include_in_schema=False)
    async def signout(request: Request):
        sessions.drop(request.cookies.get(COOKIE_NAME, ""))
        response = RedirectResponse("/signin", status_code=303)
        response.delete_cookie(COOKIE_NAME, httponly=True, secure=True, samesite="strict")
        return response


def _main() -> int:
    if len(sys.argv) != 2 or not USERNAME.fullmatch(sys.argv[1]):
        print("Usage: python -m app.pilot_access USERNAME (3–64 lowercase letters, digits, . _ or -)")
        return 2
    password = getpass.getpass("New unique pilot password (at least 16 characters): ")
    if len(password) < 16 or len(password.encode("utf-8")) > 512:
        print("Password must be at least 16 characters and at most 512 UTF-8 bytes.", file=sys.stderr)
        return 2
    if password != getpass.getpass("Confirm password: "):
        print("Passwords do not match.", file=sys.stderr)
        return 2
    credential = Credential.for_password(password)
    print(json.dumps({sys.argv[1]: f"{credential.salt.hex()}:{credential.digest.hex()}"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
