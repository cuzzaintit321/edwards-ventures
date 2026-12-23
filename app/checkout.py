"""Stripe-hosted checkout for Edwards Ventures' fixed-price pilot."""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import stripe
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.core import (
    SlidingWindowRateLimiter,
    get_client_ip,
    open_sqlite,
    resolve_db_path,
    safe_env_url,
    verify_same_origin_post,
)

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
router = APIRouter()
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))
checkout_limiter = SlidingWindowRateLimiter()
webhook_limiter = SlidingWindowRateLimiter()

SESSION_ID_RE = re.compile(r"^cs_(?:test_|live_)?[A-Za-z0-9_]{8,220}$")
MAX_WEBHOOK_BYTES = 1_048_576
PILOT_AMOUNT_CENTS = 37500

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS checkout_payments (
    session_id TEXT PRIMARY KEY,
    amount_total INTEGER NOT NULL,
    currency TEXT NOT NULL,
    customer_email TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    paid_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def _config() -> dict[str, str]:
    return {
        "stripe_key": os.getenv("STRIPE_SECRET_KEY", "").strip(),
        "webhook_secret": os.getenv("STRIPE_WEBHOOK_SECRET", "").strip(),
        "base_url": safe_env_url("CHECKOUT_BASE_URL", "http://localhost:8140").rstrip("/"),
    }


def _db_path() -> Path:
    return resolve_db_path("VENTURES_DB_PATH", "/data/ventures.db", "ventures.db", BASE_DIR)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'checkout_payments'"
    ).fetchone()
    if not has_table:
        conn.executescript(SCHEMA_SQL)


def init_checkout_db() -> None:
    """Create checkout payment ledger table if it does not yet exist."""
    with open_sqlite(_db_path()) as conn:
        conn.executescript(SCHEMA_SQL)


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    """Yield an initialized SQLite connection for checkout payment records."""
    with open_sqlite(_db_path()) as conn:
        _ensure_schema(conn)
        yield conn


def _is_verified_pilot_session(session: object) -> bool:
    metadata = getattr(session, "metadata", None) or {}
    return (
        getattr(session, "payment_status", None) == "paid"
        and getattr(session, "amount_total", None) == PILOT_AMOUNT_CENTS
        and getattr(session, "currency", None) == "usd"
        and metadata.get("product") == "lead-response-pilot"
    )


@router.get("/checkout", response_class=HTMLResponse)
def checkout_page(request: Request) -> HTMLResponse:
    """Render the Lead Response Pilot checkout preview or launch page."""
    stripe_key = _config()["stripe_key"]
    return templates.TemplateResponse(
        request,
        "checkout.html",
        {
            "enabled": stripe_key.startswith(("sk_test_", "sk_live_")),
            "test_mode": stripe_key.startswith("sk_test_"),
        },
    )


@router.post("/checkout/start")
def start_checkout(request: Request) -> RedirectResponse:
    """Create a Stripe-hosted Checkout session and redirect the user."""
    cfg = _config()
    verify_same_origin_post(request, cfg["base_url"])

    client_ip = get_client_ip(request)
    allowed, retry_after = checkout_limiter.check_and_record(
        f"checkout-start:{client_ip}",
        limit=20,
        window_seconds=60,
    )
    if not allowed:
        raise HTTPException(
            429,
            "Too many checkout requests. Please wait and try again.",
            headers={"Retry-After": str(retry_after)},
        )

    stripe_key = cfg["stripe_key"]
    if not stripe_key.startswith(("sk_test_", "sk_live_")):
        raise HTTPException(503, "Payments are not configured yet. No charge was made.")

    try:
        session = stripe.checkout.Session.create(
            api_key=stripe_key,
            mode="payment",
            line_items=[
                {
                    "price_data": {
                        "currency": "usd",
                        "unit_amount": 30000,
                        "product_data": {"name": "Lead Response System — pilot setup"},
                    },
                    "quantity": 1,
                },
                {
                    "price_data": {
                        "currency": "usd",
                        "unit_amount": 7500,
                        "product_data": {
                            "name": "Lead Response System — initial 30 days of support"
                        },
                    },
                    "quantity": 1,
                },
            ],
            customer_creation="always",
            billing_address_collection="auto",
            success_url=cfg["base_url"] + "/checkout/success?session_id={CHECKOUT_SESSION_ID}",
            cancel_url=cfg["base_url"] + "/checkout?canceled=1",
            metadata={
                "product": "lead-response-pilot",
                "package": "setup-plus-30-day-support",
            },
        )
    except stripe.StripeError as exc:
        logger.warning("Stripe checkout session creation failed")
        raise HTTPException(502, "Unable to start checkout. Please try again later.") from exc

    session_url = getattr(session, "url", "") or ""
    parsed_dest = urlparse(session_url)
    if parsed_dest.scheme != "https" or parsed_dest.hostname not in {"checkout.stripe.com"}:
        raise HTTPException(502, "Invalid checkout destination")
    return RedirectResponse(session_url, status_code=303)


@router.get("/checkout/success", response_class=HTMLResponse)
def checkout_success(request: Request, session_id: str = "") -> HTMLResponse:
    """Verify completed Stripe Checkout session before displaying confirmation."""
    stripe_key = _config()["stripe_key"]
    paid = False
    if stripe_key.startswith(("sk_test_", "sk_live_")) and SESSION_ID_RE.match(session_id):
        try:
            session = stripe.checkout.Session.retrieve(session_id, api_key=stripe_key)
            paid = _is_verified_pilot_session(session)
        except stripe.StripeError:
            logger.warning("Stripe checkout verification failed")
            paid = False
    return templates.TemplateResponse(request, "checkout_success.html", {"paid": paid})


@router.post("/stripe/webhook")
async def stripe_webhook(request: Request) -> dict[str, bool]:
    """Verify Stripe webhook signature, re-verify session with Stripe, and record payment."""
    cfg = _config()
    if not cfg["webhook_secret"] or not cfg["stripe_key"].startswith(("sk_test_", "sk_live_")):
        raise HTTPException(503, "Webhook not configured")

    client_ip = get_client_ip(request)
    allowed, retry_after = webhook_limiter.check_and_record(
        f"stripe-webhook:{client_ip}",
        limit=120,
        window_seconds=60,
    )
    if not allowed:
        raise HTTPException(
            429,
            "Webhook rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_WEBHOOK_BYTES:
                raise HTTPException(413, "Payload too large")
        except ValueError as exc:
            raise HTTPException(400, "Invalid Content-Length") from exc

    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(413, "Payload too large")

    signature = request.headers.get("stripe-signature", "")
    try:
        event = stripe.Webhook.construct_event(body, signature, cfg["webhook_secret"])
    except (ValueError, stripe.SignatureVerificationError) as exc:
        logger.warning("Invalid Stripe webhook signature ip=%s", client_ip)
        raise HTTPException(400, "Invalid webhook") from exc

    if event.type in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        incoming = event.data.object
        incoming_id = str(getattr(incoming, "id", "") or "")
        if not SESSION_ID_RE.match(incoming_id):
            raise HTTPException(400, "Invalid checkout session reference")
        try:
            session = stripe.checkout.Session.retrieve(incoming_id, api_key=cfg["stripe_key"])
        except stripe.StripeError as exc:
            logger.warning("Stripe session retrieval failed during webhook")
            raise HTTPException(502, "Unable to verify payment") from exc

        if _is_verified_pilot_session(session):
            customer_details = getattr(session, "customer_details", None)
            email = (getattr(customer_details, "email", "") if customer_details else "") or ""
            with db() as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO checkout_payments
                        (session_id, amount_total, currency, customer_email, status)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (session.id, PILOT_AMOUNT_CENTS, "usd", str(email), "Paid"),
                )
    return {"received": True}
