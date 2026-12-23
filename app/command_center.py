"""Private Command Center routes for managing ventures, leads, projects, and finances."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from app.core import (
    SlidingWindowRateLimiter,
    constant_time_equals,
    get_client_ip,
    is_placeholder_secret,
    open_sqlite,
    resolve_db_path,
    validate_email,
    validate_http_url,
)

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
router = APIRouter()
security = HTTPBasic(auto_error=False)
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))
auth_limiter = SlidingWindowRateLimiter()

CSRF_TTL_SECONDS = 28800
AUTH_LIMIT = 20
AUTH_WINDOW_SECONDS = 300

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS leads(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    interest TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'New',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS projects(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    business TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Planned',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS transactions(
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('Revenue','Expense')),
    description TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    business TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS businesses(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    stage TEXT NOT NULL DEFAULT 'Prototype',
    website TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

COUNT_QUERIES = {
    "businesses": "SELECT COUNT(*) FROM businesses",
    "leads": "SELECT COUNT(*) FROM leads",
    "projects": "SELECT COUNT(*) FROM projects",
}

LIST_QUERIES = {
    "businesses": (
        "SELECT id, name, stage, website, notes, created_at "
        "FROM businesses ORDER BY id DESC LIMIT 40"
    ),
    "leads": (
        "SELECT id, name, email, company, interest, status, notes, created_at "
        "FROM leads ORDER BY id DESC LIMIT 40"
    ),
    "projects": (
        "SELECT id, name, business, status, notes, created_at "
        "FROM projects ORDER BY id DESC LIMIT 40"
    ),
    "transactions": (
        "SELECT id, kind, description, amount_cents, business, created_at "
        "FROM transactions ORDER BY id DESC LIMIT 40"
    ),
}

UPDATE_QUERIES = {
    "businesses": "UPDATE businesses SET stage = ? WHERE id = ?",
    "leads": "UPDATE leads SET status = ? WHERE id = ?",
    "projects": "UPDATE projects SET status = ? WHERE id = ?",
}

VALID_STAGES = ("Idea", "Prototype", "Pilot", "Active", "Paused")
VALID_STATUSES = {
    "leads": ("New", "Contacted", "Qualified", "Won", "Lost"),
    "projects": ("Planned", "In progress", "Blocked", "Complete"),
    "businesses": VALID_STAGES,
}


def _config() -> dict[str, str]:
    return {
        "user": os.getenv("COMMAND_USERNAME", "admin"),
        "password": os.getenv("COMMAND_PASSWORD", ""),
        "csrf_secret": os.getenv("COMMAND_CSRF_SECRET", ""),
    }


def _db_path() -> Path:
    return resolve_db_path("VENTURES_DB_PATH", "/data/ventures.db", "ventures.db", BASE_DIR)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'businesses'"
    ).fetchone()
    if not has_table:
        conn.executescript(SCHEMA_SQL)


def init_command_db() -> None:
    """Create Command Center tables if they do not yet exist."""
    with open_sqlite(_db_path()) as conn:
        conn.executescript(SCHEMA_SQL)


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    """Yield an initialized SQLite connection for Command Center operations."""
    with open_sqlite(_db_path()) as conn:
        _ensure_schema(conn)
        yield conn


def require_admin(
    request: Request,
    credentials: Annotated[HTTPBasicCredentials | None, Depends(security)],
) -> str:
    """Enforce configured HTTP Basic credentials with brute-force rate limiting."""
    cfg = _config()
    if is_placeholder_secret(cfg["password"]) or is_placeholder_secret(cfg["csrf_secret"]):
        raise HTTPException(
            503,
            "Configure COMMAND_PASSWORD and COMMAND_CSRF_SECRET before using the dashboard",
        )

    client_ip = get_client_ip(request)
    rate_key = f"cmd-auth:{client_ip}"
    limited, retry_after = auth_limiter.is_limited(rate_key, AUTH_LIMIT, AUTH_WINDOW_SECONDS)
    if limited:
        raise HTTPException(
            429,
            "Too many authentication attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    if credentials is None:
        raise HTTPException(
            401,
            "Authentication required",
            headers={"WWW-Authenticate": 'Basic realm="Edwards Ventures Command Center"'},
        )

    valid_user = constant_time_equals(credentials.username, cfg["user"])
    valid_pass = constant_time_equals(credentials.password, cfg["password"])
    if not (valid_user and valid_pass):
        auth_limiter.record(rate_key, AUTH_WINDOW_SECONDS)
        logger.warning("Command Center authentication failed ip=%s", client_ip)
        raise HTTPException(
            401,
            "Authentication required",
            headers={"WWW-Authenticate": 'Basic realm="Edwards Ventures Command Center"'},
        )

    return cfg["user"]


def csrf_for(username: str) -> str:
    """Issue a time-bounded HMAC CSRF token bound to the authenticated username."""
    csrf_secret = _config()["csrf_secret"]
    if is_placeholder_secret(csrf_secret):
        raise HTTPException(503, "COMMAND_CSRF_SECRET is not configured")
    issued_at = int(time.time())
    nonce = secrets.token_urlsafe(12)
    payload = f"command:{username}:{issued_at}:{nonce}"
    sig = hmac.new(
        csrf_secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{issued_at}:{nonce}:{sig}"


def guard_csrf(username: str, token: str) -> None:
    """Validate timed HMAC CSRF token or raise HTTP 403."""
    csrf_secret = _config()["csrf_secret"]
    if is_placeholder_secret(csrf_secret):
        raise HTTPException(503, "COMMAND_CSRF_SECRET is not configured")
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

    payload = f"command:{username}:{issued_at}:{nonce}"
    expected_sig = hmac.new(
        csrf_secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not constant_time_equals(expected_sig, sig):
        raise HTTPException(403, "Invalid form token")


def _redirect() -> RedirectResponse:
    return RedirectResponse("/command", status_code=303)


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise HTTPException(422, f"{field_name} is required")
    return cleaned


@router.get("/command", response_class=HTMLResponse)
def command(
    request: Request,
    username: Annotated[str, Depends(require_admin)],
) -> HTMLResponse:
    """Render the private Command Center dashboard."""
    with db() as conn:
        counts = {
            name: conn.execute(sql).fetchone()[0]
            for name, sql in COUNT_QUERIES.items()
        }
        income = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM transactions WHERE kind = 'Revenue'"
        ).fetchone()[0]
        expense = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM transactions WHERE kind = 'Expense'"
        ).fetchone()[0]
        rows = {
            key: [dict(row) for row in conn.execute(sql)]
            for key, sql in LIST_QUERIES.items()
        }
        metrics = {
            "businesses": counts["businesses"],
            "leads": counts["leads"],
            "projects": counts["projects"],
            "revenue": income / 100,
            "expenses": expense / 100,
            "net": (income - expense) / 100,
        }
    return templates.TemplateResponse(
        request,
        "command.html",
        {"metrics": metrics, "rows": rows, "csrf": csrf_for(username)},
    )


@router.post("/command/businesses")
def business(
    username: Annotated[str, Depends(require_admin)],
    name: str = Form(..., max_length=100),
    stage: str = Form("Prototype"),
    website: str = Form("", max_length=250),
    notes: str = Form("", max_length=2000),
    csrf: str = Form(...),
) -> RedirectResponse:
    """Create a new tracked venture/business record."""
    guard_csrf(username, csrf)
    clean_name = _require_non_empty(name, "Business name")
    if stage not in VALID_STAGES:
        raise HTTPException(400, "Invalid stage")
    try:
        clean_website = validate_http_url(website, default="")
    except ValueError as exc:
        raise HTTPException(422, "Website must be a valid http:// or https:// URL") from exc
    with db() as conn:
        try:
            conn.execute(
                "INSERT INTO businesses(name, stage, website, notes) VALUES(?, ?, ?, ?)",
                (clean_name, stage, clean_website, notes.strip()),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "Business already exists") from exc
    return _redirect()


@router.post("/command/leads")
def lead(
    username: Annotated[str, Depends(require_admin)],
    name: str = Form(..., max_length=100),
    email: str = Form("", max_length=150),
    company: str = Form("", max_length=100),
    interest: str = Form("", max_length=150),
    notes: str = Form("", max_length=2000),
    csrf: str = Form(...),
) -> RedirectResponse:
    """Create a new tracked lead record."""
    guard_csrf(username, csrf)
    clean_name = _require_non_empty(name, "Lead name")
    clean_email = validate_email(email) if email.strip() else ""
    with db() as conn:
        conn.execute(
            "INSERT INTO leads(name, email, company, interest, notes) VALUES(?, ?, ?, ?, ?)",
            (clean_name, clean_email, company.strip(), interest.strip(), notes.strip()),
        )
    return _redirect()


@router.post("/command/projects")
def project(
    username: Annotated[str, Depends(require_admin)],
    name: str = Form(..., max_length=100),
    business: str = Form("", max_length=100),
    status: str = Form("Planned"),
    notes: str = Form("", max_length=2000),
    csrf: str = Form(...),
) -> RedirectResponse:
    """Create a new tracked project record."""
    guard_csrf(username, csrf)
    clean_name = _require_non_empty(name, "Project name")
    if status not in VALID_STATUSES["projects"]:
        raise HTTPException(400, "Invalid status")
    with db() as conn:
        conn.execute(
            "INSERT INTO projects(name, business, status, notes) VALUES(?, ?, ?, ?)",
            (clean_name, business.strip(), status, notes.strip()),
        )
    return _redirect()


@router.post("/command/transactions")
def transaction(
    username: Annotated[str, Depends(require_admin)],
    kind: str = Form(...),
    description: str = Form(..., max_length=180),
    amount: str = Form(...),
    business: str = Form("", max_length=100),
    csrf: str = Form(...),
) -> RedirectResponse:
    """Record a confirmed manual revenue or expense transaction."""
    guard_csrf(username, csrf)
    if kind not in ("Revenue", "Expense"):
        raise HTTPException(400, "Invalid type")
    clean_description = _require_non_empty(description, "Description")
    try:
        value = Decimal(amount.strip())
        if (
            not value.is_finite()
            or value <= 0
            or value.as_tuple().exponent < -2
            or value > Decimal(100000000)
        ):
            raise ValueError("Amount out of range")
        cents = int(value * 100)
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(
            400,
            "Enter a positive amount with at most two decimal places",
        ) from exc
    with db() as conn:
        conn.execute(
            "INSERT INTO transactions(kind, description, amount_cents, business) VALUES(?, ?, ?, ?)",
            (kind, clean_description, cents, business.strip()),
        )
    return _redirect()


@router.post("/command/status")
def update_status(
    username: Annotated[str, Depends(require_admin)],
    kind: str = Form(...),
    row_id: int = Form(...),
    status: str = Form(...),
    csrf: str = Form(...),
) -> RedirectResponse:
    """Update status or stage for an existing lead, project, or business."""
    guard_csrf(username, csrf)
    update_sql = UPDATE_QUERIES.get(kind)
    if update_sql is None or status not in VALID_STATUSES[kind] or row_id <= 0:
        raise HTTPException(400, "Invalid update")
    with db() as conn:
        cursor = conn.execute(update_sql, (status, row_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, "Record not found")
    return _redirect()
