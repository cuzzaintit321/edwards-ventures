"""Unit, integration, and security regression tests for Lead Response System."""

from __future__ import annotations

import base64
import importlib
import sys
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient


def _load_app(monkeypatch: pytest.MonkeyPatch, db_path: Path) -> ModuleType:
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    monkeypatch.setenv("ADMIN_PASSWORD", "some-good-demo-password-12345")
    monkeypatch.setenv("APP_SECRET", "test-secret-which-is-not-for-production")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    sys.modules.pop("app.main", None)
    appmod = importlib.import_module("app.main")
    appmod.auth_limiter.clear()
    appmod.inquire_limiter.clear()
    return appmod


def test_full_flow(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    appmod = _load_app(monkeypatch, tmp_path / "leads.db")
    with TestClient(appmod.app) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert home.headers["x-content-type-options"] == "nosniff"
        assert home.headers["x-frame-options"] == "DENY"
        assert client.get("/static/style.css").status_code == 200
        assert client.get("/dashboard").status_code == 401

        r = client.post(
            "/inquire",
            data={
                "name": "Sample Tester",
                "email": "test@example.org",
                "company": "Test Shop",
                "service": "Lead Response Setup",
                "message": "Please help us organize incoming requests.",
            },
            follow_redirects=False,
        )
        assert r.status_code == 303

        auth = ("admin", "some-good-demo-password-12345")
        dash = client.get("/dashboard", auth=auth)
        assert dash.status_code == 200
        assert dash.headers["cache-control"] == "no-store"
        assert "Sample Tester" in dash.text

        draft_tok = appmod.token_for(1, "draft")
        assert (
            client.post(
                "/leads/1/draft",
                data={"token": draft_tok},
                auth=auth,
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert "Template demo" in client.get("/dashboard", auth=auth).text

        status_tok = appmod.token_for(1, "status")
        assert (
            client.post(
                "/leads/1/status",
                data={"token": status_tok, "status": "Qualified"},
                auth=auth,
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert "Qualified" in client.get("/dashboard", auth=auth).text
        assert client.get("/health").json() == {"status": "ok"}


def test_security_validation_csrf_rate_limit_and_xss(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    appmod = _load_app(monkeypatch, tmp_path / "leads.db")
    auth = ("admin", "some-good-demo-password-12345")

    with TestClient(appmod.app) as client:
        # Cross-site POST rejected
        assert (
            client.post(
                "/inquire",
                headers={"Origin": "https://evil.example"},
                data={
                    "name": "Tester",
                    "email": "t@example.org",
                    "service": "Other",
                    "message": "Long enough inquiry message.",
                },
            ).status_code
            == 403
        )

        # Whitespace-only name / invalid email / invalid service rejected
        assert (
            client.post(
                "/inquire",
                data={
                    "name": "   ",
                    "email": "t@example.org",
                    "service": "Other",
                    "message": "Long enough inquiry message.",
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/inquire",
                data={
                    "name": "Valid Name",
                    "email": "bad\n@example.org",
                    "service": "Other",
                    "message": "Long enough inquiry message.",
                },
            ).status_code
            == 422
        )

        # Honeypot redirects without persisting
        assert (
            client.post(
                "/inquire",
                data={
                    "name": "Spam Bot",
                    "email": "bot@example.org",
                    "service": "Other",
                    "message": "Spam message content here.",
                    "website": "https://spam.example",
                },
                follow_redirects=False,
            ).status_code
            == 303
        )

        # XSS payload is safely HTML-escaped on dashboard
        assert (
            client.post(
                "/inquire",
                data={
                    "name": "XSS <script>alert(1)</script>",
                    "email": "xss@example.org",
                    "company": "<b>Bold</b>",
                    "service": "Other",
                    "message": "Checking <img src=x onerror=alert(1)> escaping.",
                },
                follow_redirects=False,
            ).status_code
            == 303
        )
        rendered = client.get("/dashboard", auth=auth).text
        assert "Spam Bot" not in rendered
        assert "<script>alert(1)</script>" not in rendered
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
        assert "<img src=x onerror=alert(1)>" not in rendered

        # Forged CSRF token rejected
        assert (
            client.post(
                "/leads/1/status",
                data={"token": "bad-token", "status": "Won"},
                auth=auth,
            ).status_code
            == 403
        )

        # Non-ASCII Basic Auth header handled safely with 401
        non_ascii = base64.b64encode("admin:üser".encode()).decode("ascii")
        assert (
            client.get("/dashboard", headers={"Authorization": f"Basic {non_ascii}"}).status_code
            == 401
        )

        # Rate limit on /inquire
        appmod.inquire_limiter.clear()
        for _ in range(appmod.INQUIRE_LIMIT):
            r = client.post(
                "/inquire",
                data={
                    "name": "Burst Tester",
                    "email": "burst@example.org",
                    "service": "Other",
                    "message": "Testing inquiry rate limit threshold.",
                },
                follow_redirects=False,
            )
            assert r.status_code == 303
        limited = client.post(
            "/inquire",
            data={
                "name": "Burst Tester",
                "email": "burst@example.org",
                "service": "Other",
                "message": "Testing inquiry rate limit threshold.",
            },
        )
        assert limited.status_code == 429


def test_fail_closed_and_generic_500(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    appmod = _load_app(monkeypatch, tmp_path / "leads.db")
    monkeypatch.setenv("ADMIN_PASSWORD", "CHANGE_TO_A_LONG_UNIQUE_PASSWORD")
    with TestClient(appmod.app) as client:
        assert client.get("/dashboard", auth=("admin", "CHANGE_TO_A_LONG_UNIQUE_PASSWORD")).status_code == 503

    monkeypatch.setenv("ADMIN_PASSWORD", "some-good-demo-password-12345")

    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("secret stack trace text")

    with TestClient(appmod.app, raise_server_exceptions=False) as client:
        monkeypatch.setattr(appmod, "db", boom)
        resp = client.get("/dashboard", auth=("admin", "some-good-demo-password-12345"))
        assert resp.status_code == 500
        assert resp.json() == {"detail": "Internal server error"}
        assert "secret stack trace text" not in resp.text
