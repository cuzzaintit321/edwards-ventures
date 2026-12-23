"""Unit, integration, and security regression tests for Edwards Ventures."""

from __future__ import annotations

import base64
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
import stripe
from fastapi.testclient import TestClient

from app import checkout, command_center
from app.main import app


@pytest.fixture
def configured_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "ventures.db"
    monkeypatch.setenv("VENTURES_DB_PATH", str(db_path))
    monkeypatch.setenv("COMMAND_USERNAME", "admin")
    monkeypatch.setenv("COMMAND_PASSWORD", "strong-command-password-12345")
    monkeypatch.setenv("COMMAND_CSRF_SECRET", "strong-command-csrf-secret-67890")
    monkeypatch.setenv("CHECKOUT_BASE_URL", "http://localhost:8140")
    monkeypatch.setenv("LEAD_RESPONSE_URL", "http://localhost:8150/")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    command_center.auth_limiter.clear()
    checkout.checkout_limiter.clear()
    checkout.webhook_limiter.clear()
    return db_path


def test_website_assets_and_security_headers(configured_env: Path) -> None:
    with TestClient(app) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert "FlowForge AI" in home.text
        assert 'href="http://localhost:8140/"' not in home.text
        assert home.headers["x-content-type-options"] == "nosniff"
        assert home.headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in home.headers["content-security-policy"]
        assert client.get("/static/style.css").status_code == 200
        assert client.get("/static/checkout.css").status_code == 200
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}


def test_health_fails_closed_when_database_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bad_path = tmp_path / "not_a_dir"
    bad_path.write_text("file-blocking-dir")
    monkeypatch.setenv("VENTURES_DB_PATH", str(bad_path / "ventures.db"))
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json() == {"status": "error"}


def test_command_center_fails_closed_without_secrets(
    configured_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COMMAND_PASSWORD", "CHANGE_ME")
    with TestClient(app) as client:
        resp = client.get("/command", auth=("admin", "CHANGE_ME"))
        assert resp.status_code == 503


def test_command_center_requires_auth_on_all_routes(configured_env: Path) -> None:
    with TestClient(app) as client:
        assert client.get("/command").status_code == 401
        for path in (
            "/command/businesses",
            "/command/leads",
            "/command/projects",
            "/command/transactions",
            "/command/status",
        ):
            assert client.post(path, data={"csrf": "fake"}).status_code == 401

        assert client.get("/command", auth=("admin", "wrong-pass")).status_code == 401

        non_ascii_token = base64.b64encode("admin:pässwörd".encode()).decode("ascii")
        resp = client.get("/command", headers={"Authorization": f"Basic {non_ascii_token}"})
        assert resp.status_code == 401


def test_command_center_auth_rate_limiting(configured_env: Path) -> None:
    with TestClient(app) as client:
        for _ in range(command_center.AUTH_LIMIT):
            r = client.get("/command", auth=("admin", "wrong-password"))
            assert r.status_code == 401
        blocked = client.get("/command", auth=("admin", "wrong-password"))
        assert blocked.status_code == 429
        assert "retry-after" in blocked.headers


def test_command_center_crud_csrf_validation_and_xss_escaping(configured_env: Path) -> None:
    auth = ("admin", "strong-command-password-12345")
    with TestClient(app) as client:
        dash = client.get("/command", auth=auth)
        assert dash.status_code == 200
        assert dash.headers["cache-control"] == "no-store"

        assert (
            client.post(
                "/command/leads",
                auth=auth,
                data={"name": "Bad CSRF", "csrf": "forged-token"},
                follow_redirects=False,
            ).status_code
            == 403
        )

        token = command_center.csrf_for("admin")

        assert (
            client.post(
                "/command/businesses",
                auth=auth,
                data={
                    "name": "Evil URL Corp",
                    "stage": "Prototype",
                    "website": "javascript:alert(1)",
                    "csrf": token,
                },
            ).status_code
            == 422
        )

        assert (
            client.post(
                "/command/businesses",
                auth=auth,
                data={
                    "name": "Test Venture <script>alert(1)</script>",
                    "stage": "Pilot",
                    "website": "https://example.com",
                    "notes": "'; DROP TABLE businesses; --",
                    "csrf": token,
                },
                follow_redirects=False,
            ).status_code
            == 303
        )

        assert (
            client.post(
                "/command/businesses",
                auth=auth,
                data={
                    "name": "Test Venture <script>alert(1)</script>",
                    "stage": "Pilot",
                    "csrf": token,
                },
            ).status_code
            == 409
        )

        assert (
            client.post(
                "/command/leads",
                auth=auth,
                data={
                    "name": "Alice <img src=x onerror=alert(1)>",
                    "email": "alice@example.org",
                    "company": "Acme",
                    "interest": "Pilot",
                    "notes": "Needs follow-up",
                    "csrf": token,
                },
                follow_redirects=False,
            ).status_code
            == 303
        )

        assert (
            client.post(
                "/command/leads",
                auth=auth,
                data={
                    "name": "Bad Email",
                    "email": "bad\nHeader: injected",
                    "csrf": token,
                },
            ).status_code
            == 422
        )

        assert (
            client.post(
                "/command/projects",
                auth=auth,
                data={
                    "name": "Onboarding",
                    "business": "Test Venture",
                    "status": "In progress",
                    "csrf": token,
                },
                follow_redirects=False,
            ).status_code
            == 303
        )

        assert (
            client.post(
                "/command/transactions",
                auth=auth,
                data={
                    "kind": "Revenue",
                    "description": "Pilot Fee",
                    "amount": "375.00",
                    "csrf": token,
                },
                follow_redirects=False,
            ).status_code
            == 303
        )

        assert (
            client.post(
                "/command/transactions",
                auth=auth,
                data={
                    "kind": "Revenue",
                    "description": "Invalid",
                    "amount": "12.345",
                    "csrf": token,
                },
            ).status_code
            == 400
        )

        assert (
            client.post(
                "/command/status",
                auth=auth,
                data={"kind": "leads", "row_id": 1, "status": "Qualified", "csrf": token},
                follow_redirects=False,
            ).status_code
            == 303
        )

        assert (
            client.post(
                "/command/status",
                auth=auth,
                data={"kind": "leads", "row_id": 9999, "status": "Qualified", "csrf": token},
            ).status_code
            == 404
        )

        rendered = client.get("/command", auth=auth).text
        assert "<script>alert(1)</script>" not in rendered
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
        assert "<img src=x onerror=alert(1)>" not in rendered
        assert "&lt;img src=x onerror=alert(1)&gt;" in rendered
        assert "$375.00" in rendered
        assert "Qualified" in rendered


def test_checkout_preview_and_stripe_flows(
    configured_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TestClient(app) as client:
        page = client.get("/checkout")
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-store"
        assert "Checkout preview only" in page.text
        assert client.post("/checkout/start").status_code == 503
        assert client.post("/stripe/webhook", content=b"{}").status_code == 503

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mockkey1234567890")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_mocksecret1234567890")

    with TestClient(app) as client:
        assert "Proceed to secure checkout" in client.get("/checkout").text

        cross = client.post(
            "/checkout/start",
            headers={"Origin": "https://evil.example"},
        )
        assert cross.status_code == 403

        monkeypatch.setattr(
            stripe.checkout.Session,
            "create",
            lambda **_kwargs: SimpleNamespace(url="https://evil.example/phish"),
        )
        assert client.post("/checkout/start", follow_redirects=False).status_code == 502

        monkeypatch.setattr(
            stripe.checkout.Session,
            "create",
            lambda **_kwargs: SimpleNamespace(url="https://checkout.stripe.com/c/pay/cs_test_12345678"),
        )
        ok_start = client.post("/checkout/start", follow_redirects=False)
        assert ok_start.status_code == 303
        assert ok_start.headers["location"] == "https://checkout.stripe.com/c/pay/cs_test_12345678"

        monkeypatch.setattr(
            stripe.checkout.Session,
            "retrieve",
            lambda _sid, **_kwargs: SimpleNamespace(
                id="cs_test_12345678",
                payment_status="paid",
                amount_total=37500,
                currency="usd",
                metadata={"product": "lead-response-pilot"},
                customer_details=SimpleNamespace(email="buyer@example.org"),
            ),
        )
        confirmed = client.get("/checkout/success?session_id=cs_test_12345678")
        assert confirmed.status_code == 200
        assert "Payment <em>confirmed.</em>" in confirmed.text

        unverified = client.get("/checkout/success?session_id=not-a-valid-session")
        assert unverified.status_code == 200
        assert "Payment not <em>verified.</em>" in unverified.text

        assert (
            client.post(
                "/stripe/webhook",
                content=b"{}",
                headers={"stripe-signature": "invalid"},
            ).status_code
            == 400
        )

        oversized = b"x" * (checkout.MAX_WEBHOOK_BYTES + 1)
        assert client.post("/stripe/webhook", content=oversized).status_code == 413

        fake_event = SimpleNamespace(
            type="checkout.session.completed",
            data=SimpleNamespace(object=SimpleNamespace(id="cs_test_12345678")),
        )
        monkeypatch.setattr(
            stripe.Webhook,
            "construct_event",
            lambda *_args, **_kwargs: fake_event,
        )
        payload = json.dumps({"type": "checkout.session.completed"}).encode()
        webhook_resp = client.post(
            "/stripe/webhook",
            content=payload,
            headers={"stripe-signature": "valid-mock"},
        )
        assert webhook_resp.status_code == 200
        assert webhook_resp.json() == {"received": True}
        # Idempotent replay should also succeed cleanly without duplicating rows
        assert (
            client.post(
                "/stripe/webhook",
                content=payload,
                headers={"stripe-signature": "valid-mock"},
            ).status_code
            == 200
        )

    conn = sqlite3.connect(str(configured_env))
    rows = conn.execute("SELECT session_id, amount_total, customer_email FROM checkout_payments").fetchall()
    conn.close()
    assert rows == [("cs_test_12345678", 37500, "buyer@example.org")]


def test_unhandled_exception_returns_generic_500(
    configured_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("sensitive internal trace details")

    monkeypatch.setattr(command_center, "db", boom)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/command", auth=("admin", "strong-command-password-12345"))
        assert resp.status_code == 500
        assert resp.json() == {"detail": "Internal server error"}
        assert "sensitive internal trace details" not in resp.text
