"""Shared security, database, validation, and HTTP middleware helpers."""

from __future__ import annotations

import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request, Response

EMAIL_RE = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+$")
PLACEHOLDER_PREFIXES = ("change", "replace", "your_", "example")
DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'none'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self' https://checkout.stripe.com; "
    "frame-ancestors 'none'; "
    "img-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'"
)


def configure_logging() -> None:
    """Configure structured application logging without altering root handlers unnecessarily."""
    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=level,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
    else:
        root.setLevel(level)


def resolve_db_path(
    env_var: str,
    container_default: str,
    local_filename: str,
    base_dir: Path,
) -> Path:
    """Resolve SQLite path from env var, container volume, or local data directory."""
    configured = os.getenv(env_var, "").strip()
    if configured:
        return Path(configured)
    if Path("/data").is_dir():
        return Path(container_default)
    return base_dir / "data" / local_filename


@contextmanager
def open_sqlite(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open a WAL-mode SQLite connection with foreign keys and busy timeout."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 20000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA synchronous = NORMAL")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def is_placeholder_secret(value: str) -> bool:
    """Return True if a secret value is empty, too short, or a placeholder string."""
    stripped = value.strip()
    if len(stripped) < 8:
        return True
    lowered = stripped.lower()
    if lowered.startswith(PLACEHOLDER_PREFIXES):
        return True
    return lowered in {"default", "testing", "sample"}


def constant_time_equals(a: str, b: str) -> bool:
    """Compare two strings in constant time using UTF-8 bytes."""
    return secrets.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def validate_http_url(url: str, *, allow_relative: bool = False, default: str = "") -> str:
    """Validate an HTTP(S) URL or safe relative path; return default if blank."""
    cleaned = url.strip()
    if not cleaned:
        return default
    if allow_relative and cleaned.startswith("/") and not cleaned.startswith("//"):
        return cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must use http:// or https:// with a valid host")
    return cleaned


def safe_env_url(env_var: str, default: str, *, allow_relative: bool = False) -> str:
    """Read an HTTP(S) URL from environment, falling back to default if invalid."""
    raw = os.getenv(env_var, "").strip()
    if not raw:
        return default
    try:
        return validate_http_url(raw, allow_relative=allow_relative, default=default)
    except ValueError:
        return default


def validate_email(email: str) -> str:
    """Validate and normalize an email address, rejecting control chars and angle brackets."""
    cleaned = email.strip()
    if not cleaned or len(cleaned) > 150 or not EMAIL_RE.match(cleaned):
        raise HTTPException(422, "Invalid email address")
    return cleaned


def get_client_ip(request: Request) -> str:
    """Extract client IP, honoring X-Forwarded-For only when TRUST_PROXY_HEADERS=1."""
    if os.getenv("TRUST_PROXY_HEADERS", "0") == "1":
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def verify_same_origin_post(request: Request, allowed_base_url: str = "") -> None:
    """Reject obvious cross-site browser POST requests using Fetch Metadata and Origin."""
    sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
    if sec_fetch_site == "cross-site":
        raise HTTPException(403, "Cross-site form submission rejected")

    origin = request.headers.get("origin", "").strip()
    if not origin:
        return

    parsed_origin = urlparse(origin)
    if parsed_origin.scheme not in {"http", "https"} or not parsed_origin.netloc:
        raise HTTPException(403, "Invalid request origin")

    allowed_origins: set[tuple[str, str]] = set()
    req_scheme = request.url.scheme
    host_header = request.headers.get("host", "").strip()
    if host_header:
        allowed_origins.add((req_scheme, host_header))
    if request.url.netloc:
        allowed_origins.add((req_scheme, request.url.netloc))
    if allowed_base_url:
        parsed_base = urlparse(allowed_base_url)
        if parsed_base.scheme and parsed_base.netloc:
            allowed_origins.add((parsed_base.scheme, parsed_base.netloc))

    if (parsed_origin.scheme, parsed_origin.netloc) not in allowed_origins:
        raise HTTPException(403, "Origin mismatch")


def apply_security_headers(
    request: Request,
    response: Response,
    *,
    sensitive_prefixes: tuple[str, ...],
) -> Response:
    """Attach standard HTTP security headers and no-store cache headers where required."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", DEFAULT_CSP)

    path = request.url.path
    if any(path.startswith(prefix) for prefix in sensitive_prefixes):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"

    is_https = request.url.scheme == "https"
    if not is_https and os.getenv("TRUST_PROXY_HEADERS", "0") == "1":
        is_https = request.headers.get("x-forwarded-proto", "").lower() == "https"
    if is_https:
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )
    return response


class SlidingWindowRateLimiter:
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
        stale_keys = [
            key
            for key, dq in self._events.items()
            if not dq or dq[-1] <= cutoff
        ]
        for key in stale_keys:
            self._events.pop(key, None)
        while len(self._events) >= self._max_keys:
            oldest_key = next(iter(self._events))
            self._events.pop(oldest_key, None)

    def is_limited(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Return (limited, retry_after_seconds) without recording a new event."""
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
                retry_after = max(1, int(dq[0] + window_seconds - now) + 1)
                return True, retry_after
            return False, 0

    def record(self, key: str, window_seconds: int) -> None:
        """Record an event timestamp for the given key."""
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
        """Check limit and atomically record event if allowed."""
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
                retry_after = max(1, int(dq[0] + window_seconds - now) + 1)
                return False, retry_after
            dq.append(now)
            return True, 0

    def clear(self) -> None:
        """Clear all recorded rate-limit buckets."""
        with self._lock:
            self._events.clear()
