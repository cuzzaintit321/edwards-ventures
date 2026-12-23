"""Lead Response System web application, intake form, and private dashboard."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent.parent

EMAIL_RE = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+$")
PLACEHOLDER_PREFIXES = ("change", "replace", "your_", "example")
VALID_SERVICES = ("Lead Response Setup", "Workflow Consultation", "Other")
VALID_STATUSES = ("New", "Contacted", "Qualified", "Won", "Lost")
CSRF_TTL_SECONDS = 28800
AUTH_LIMIT = 20
AUTH_WINDOW_SECONDS = 300
INQUIRE_LIMIT = 20
INQUIRE_WINDOW_SECONDS = 60

DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'none'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'; "
    "img-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'"
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    service TEXT NOT NULL,
    message TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'New',
    draft TEXT NOT NULL DEFAULT '',
    draft_mode TEXT NOT NULL DEFAULT 'Not generated'
);
"""


class _RateLimiter:
    """Thread-safe bounded in-memory sliding-window rate limiter."""

    def __init__(self, max_keys: int = 10000) -> None:
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}

    def _prune(self, dq: deque[float], cutoff: float) -> None:
        while dq and dq[0] <= cutoff:
            dq.popleft()

    def _evict_if_full(self, cutoff: float) -> None:
        if len(self._events) < self._max_keys:
            return
        stale = [k for k, dq in self._events.items() if not dq or dq[-1] <= cutoff]
        for k in stale:
            self._events.pop(k, None)
        while len(self._events) >= self._max_keys:
            self._events.pop(next(iter(self._events)), None)

    def is_limited(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._events.get(key)
            if not dq:
                return False, 0
            self._prune(dq, cutoff)
            if not dq:
                self._events.pop(key, None)
                return False, 0
            if len(dq) >= limit:
                return True, max(1, int(dq[0] + window_seconds - now) + 1)
            return False, 0

    def record(self, key: str, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            if key not in self._events:
                self._evict_if_full(cutoff)
                self._events[key] = deque()
            dq = self._events[key]
            self._prune(dq, cutoff)
            dq.append(now)

    def check_and_record(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._events.get(key)
            if dq is None:
                self._evict_if_full(cutoff)
                dq = deque()
                self._events[key] = dq
            else:
                self._prune(dq, cutoff)
            if len(dq) >= limit:
                return False, max(1, int(dq[0] + window_seconds - now) + 1)
            dq.append(now)
            return True, 0

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


security = HTTPBasic(auto_error=False)
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))
auth_limiter = _RateLimiter()
inquire_limiter = _RateLimiter()


def _config() -> dict[str, str]:
    return {
        "user": os.getenv("ADMIN_USERNAME", "admin"),
        "password": os.getenv("ADMIN_PASSWORD", ""),
        "secret": os.getenv("APP_SECRET", ""),
        "business": os.getenv("BUSINESS_NAME", "Edwards Ventures"),
    }


def _db_path() -> Path:
    configured = os.getenv("DATABASE_PATH", "").strip()
    if configured:
        return Path(configured)
    if Path("/data").is_dir():
        return Path("/data/leads.sqlite3")
    return BASE_DIR / "data" / "leads.sqlite3"


def _is_placeholder(value: str) -> bool:
    stripped = value.strip()
    if len(stripped) < 8:
        return True
    lowered = stripped.lower()
    return lowered.startswith(PLACEHOLDER_PREFIXES) or lowered in {
        "default",
        "testing",
        "sample",
    }


def _constant_time_equals(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _safe_url(env_var: str, default: str) -> str:
    raw = os.getenv(env_var, "").strip()
    if not raw:
        return default
    if raw.startswith("/") and not raw.startswith("//"):
        return raw
    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return raw
    return default


def _client_ip(request: Request) -> str:
    if os.getenv("TRUST_PROXY_HEADERS", "0") == "1":
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _verify_same_origin(request: Request) -> None:
    if request.headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
        raise HTTPException(403, "Cross-site request rejected")
    origin = request.headers.get("origin", "").strip()
    if not origin:
        return
    parsed_origin = urlparse(origin)
    host_header = request.headers.get("host", "").strip()
    allowed = {(request.url.scheme, host_header)} if host_header else set()
    if request.url.netloc:
        allowed.add((request.url.scheme, request.url.netloc))
    if (parsed_origin.scheme, parsed_origin.netloc) not in allowed:
        raise HTTPException(403, "Origin mismatch")


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    """Yield a WAL-mode SQLite connection with schema guaranteed."""
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 20000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA synchronous = NORMAL")
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'leads'"
        ).fetchone()
        if not has_table:
            conn.executescript(SCHEMA_SQL)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Ensure the leads table exists at startup."""
    with db() as conn:
        conn.executescript(SCHEMA_SQL)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Configure logging and initialize SQLite schema on startup."""
    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    init_db()
    logger.info("Lead Response System started")
    try:
        yield
    finally:
        logger.info("Lead Response System shutting down")


app = FastAPI(
    title="Edwards Ventures | Lead Response System",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")


@app.middleware("http")
async def security_headers_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Attach security headers and no-store cache control on private routes."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", DEFAULT_CSP)
    if request.url.path.startswith(("/dashboard", "/leads")):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Return a generic 500 error without exposing tracebacks."""
    logger.exception("Unhandled error path=%s", request.url.path, exc_info=exc)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


def require_admin(
    request: Request,
    credentials: Annotated[HTTPBasicCredentials | None, Depends(security)],
) -> str:
    """Authenticate dashboard users via configured HTTP Basic credentials."""
    cfg = _config()
    if _is_placeholder(cfg["password"]) or _is_placeholder(cfg["secret"]):
        raise HTTPException(
            503,
            "Set ADMIN_PASSWORD and APP_SECRET in .env before using dashboard",
        )

    client_ip = _client_ip(request)
    rate_key = f"lead-auth:{client_ip}"
    limited, retry_after = auth_limiter.is_limited(rate_key, AUTH_LIMIT, AUTH_WINDOW_SECONDS)
    if limited:
        raise HTTPException(
            429,
            "Too many authentication attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    if credentials is None or not (
        _constant_time_equals(credentials.username, cfg["user"])
        and _constant_time_equals(credentials.password, cfg["password"])
    ):
        auth_limiter.record(rate_key, AUTH_WINDOW_SECONDS)
        logger.warning("Lead dashboard auth failed ip=%s", client_ip)
        raise HTTPException(
            401,
            "Admin access required",
            headers={"WWW-Authenticate": 'Basic realm="Private Lead Dashboard"'},
        )
    return cfg["user"]


def token_for(lead_id: int, purpose: str) -> str:
    """Generate a timed HMAC form token scoped to a lead ID and action purpose."""
    secret = _config()["secret"]
    if _is_placeholder(secret):
        raise HTTPException(503, "Set APP_SECRET in .env")
    issued_at = int(time.time())
    nonce = secrets.token_urlsafe(12)
    payload = f"{lead_id}:{purpose}:{issued_at}:{nonce}"
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{issued_at}:{nonce}:{sig}"


def verify_token(lead_id: int, purpose: str, token: str) -> None:
    """Validate a timed HMAC form token or raise HTTP 403."""
    secret = _config()["secret"]
    if _is_placeholder(secret):
        raise HTTPException(503, "Set APP_SECRET in .env")
    parts = token.split(":")
    if len(parts) != 3:
        raise HTTPException(403, "Invalid form token")
    issued_at_raw, nonce, sig = parts
    try:
        issued_at = int(issued_at_raw)
    except ValueError as exc:
        raise HTTPException(403, "Invalid form token") from exc
    now = int(time.time())
    if now - issued_at > CSRF_TTL_SECONDS or issued_at - now > 60:
        raise HTTPException(403, "Expired form token")
    payload = f"{lead_id}:{purpose}:{issued_at}:{nonce}"
    expected_sig = hmac.new(
        secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not _constant_time_equals(expected_sig, sig):
        raise HTTPException(403, "Invalid form token")


def draft_reply(name: str, service: str, _message: str) -> str:
    """Generate a deterministic response template requiring human review."""
    business = _config()["business"]
    first = name.strip().split()[0] if name.strip() else "there"
    return (
        f"Hi {first},\n\nThank you for contacting us about {service.lower()}. "
        "We received your request and would be glad to learn more. "
        "Could you share your ideal timeline and any key requirements? "
        f"We can then discuss a suitable next step.\n\nBest,\n{business}"
    )


@app.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    """Render the public Lead Response System landing and intake page."""
    cfg = _config()
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "business": cfg["business"],
            "ventures_home_url": _safe_url("VENTURES_HOME_URL", "http://localhost:8140/"),
            "checkout_url": _safe_url("VENTURES_CHECKOUT_URL", "http://localhost:8140/checkout"),
        },
    )


@app.post("/inquire")
def inquire(
    request: Request,
    name: str = Form(..., min_length=2, max_length=100),
    email: str = Form(..., max_length=150),
    company: str = Form("", max_length=120),
    service: str = Form(...),
    message: str = Form(..., min_length=10, max_length=3000),
    website: str = Form(""),
) -> RedirectResponse:
    """Validate and store a public customer inquiry."""
    _verify_same_origin(request)
    if website:
        return RedirectResponse("/thanks", 303)

    client_ip = _client_ip(request)
    allowed, retry_after = inquire_limiter.check_and_record(
        f"inquire:{client_ip}",
        limit=INQUIRE_LIMIT,
        window_seconds=INQUIRE_WINDOW_SECONDS,
    )
    if not allowed:
        raise HTTPException(
            429,
            "Too many inquiries submitted. Please wait and try again.",
            headers={"Retry-After": str(retry_after)},
        )

    clean_name = name.strip()
    clean_email = email.strip()
    clean_message = message.strip()
    if len(clean_name) < 2:
        raise HTTPException(422, "Name must be at least 2 characters")
    if len(clean_message) < 10:
        raise HTTPException(422, "Message must be at least 10 characters")
    if not EMAIL_RE.match(clean_email):
        raise HTTPException(422, "Invalid email")
    if service not in VALID_SERVICES:
        raise HTTPException(422, "Invalid service")

    with db() as conn:
        conn.execute(
            "INSERT INTO leads(name, email, company, service, message) VALUES(?, ?, ?, ?, ?)",
            (clean_name, clean_email, company.strip(), service, clean_message),
        )
    return RedirectResponse("/thanks", 303)


@app.get("/thanks", response_class=HTMLResponse)
def thanks(request: Request) -> HTMLResponse:
    """Render inquiry confirmation page."""
    return templates.TemplateResponse(request, "thanks.html", {"business": _config()["business"]})


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> HTMLResponse:
    """Render private lead-management dashboard."""
    with db() as conn:
        leads = [
            dict(row)
            for row in conn.execute("SELECT * FROM leads ORDER BY id DESC LIMIT 200")
        ]
    for lead in leads:
        lead["draft_token"] = token_for(lead["id"], "draft")
        lead["status_token"] = token_for(lead["id"], "status")
    totals = {s: sum(lead["status"] == s for lead in leads) for s in VALID_STATUSES}
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "business": _config()["business"],
            "leads": leads,
            "totals": totals,
            "ventures_home_url": _safe_url("VENTURES_HOME_URL", "http://localhost:8140/"),
        },
    )


@app.post("/leads/{lead_id}/draft")
def generate_draft(
    lead_id: int,
    _admin: Annotated[str, Depends(require_admin)],
    token: str = Form(...),
) -> RedirectResponse:
    """Generate and persist a template draft response for human review."""
    verify_token(lead_id, "draft", token)
    with db() as conn:
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not lead:
            raise HTTPException(404, "Lead not found")
        draft = draft_reply(lead["name"], lead["service"], lead["message"])
        conn.execute(
            "UPDATE leads SET draft = ?, draft_mode = ? WHERE id = ?",
            (draft, "Template demo (human review required)", lead_id),
        )
    return RedirectResponse(f"/dashboard#lead-{lead_id}", 303)


@app.post("/leads/{lead_id}/status")
def set_status(
    lead_id: int,
    _admin: Annotated[str, Depends(require_admin)],
    status: str = Form(...),
    token: str = Form(...),
) -> RedirectResponse:
    """Update workflow status for an existing lead."""
    verify_token(lead_id, "status", token)
    if status not in VALID_STATUSES:
        raise HTTPException(422, "Invalid status")
    with db() as conn:
        if not conn.execute("SELECT id FROM leads WHERE id = ?", (lead_id,)).fetchone():
            raise HTTPException(404, "Lead not found")
        conn.execute("UPDATE leads SET status = ? WHERE id = ?", (status, lead_id))
    return RedirectResponse(f"/dashboard#lead-{lead_id}", 303)


@app.get("/health")
def health() -> Response:
    """Verify application and SQLite database readiness."""
    try:
        with db() as conn:
            conn.execute("SELECT 1").fetchone()
    except (sqlite3.Error, OSError):
        logger.exception("Lead database health probe failed")
        return JSONResponse({"status": "error"}, status_code=503)
    return JSONResponse({"status": "ok"})
