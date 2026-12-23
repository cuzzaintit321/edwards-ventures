# Changelog

All notable changes to this repository are documented in this file.

## [Unreleased]

### Security
- Enforced HTTP Basic authentication (`require_admin`) across all `/command*` routes in `app/command_center.py`.
- Upgraded CSRF protection in both `app/` and `lead-response-business/` to timed, nonce-backed HMAC-SHA256 tokens with fail-closed secret checks.
- Eliminated dynamic SQL string interpolation in `app/command_center.py` using static query maps and added constant-time UTF-8 credential comparisons.
- Added in-memory sliding-window rate limiting on admin auth attempts, `/checkout/start`, `/stripe/webhook`, and `/inquire`.
- Added HTTP security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Content-Security-Policy`, `Cache-Control: no-store` on sensitive paths, and conditional `Strict-Transport-Security`).
- Added browser `Origin` and `Sec-Fetch-Site` verification on public `POST` endpoints, strict URL/email/input validation, and Stripe webhook payload limits.
- Hardened `Dockerfile` and `docker-compose.yml` configurations (`cap_drop: ALL`, `no-new-privileges:true`, `read_only: true`, `/tmp` tmpfs, `HEALTHCHECK`, `.dockerignore`, and `.env.example`).

### Reliability & Ops
- Added FastAPI `lifespan` startup/shutdown handlers, SQLite `WAL` mode, foreign key enforcement, `busy_timeout=20000`, and explicit transaction rollback on exceptions.
- Updated `/health` endpoints to actively probe SQLite connectivity and return `503` when unavailable.
- Added generic `500` exception handlers to prevent stack trace leakage.
- Removed stale committed backup snapshot files (`backup-before-checkout-20261029-205552/` and `app/main.py.link-backup`).

### Testing & Documentation
- Expanded automated test suites across `tests/test_app.py` and `lead-response-business/tests/test_app.py` covering auth, CSRF, rate limiting, XSS escaping, input validation, Stripe checkout/webhooks, DB health failures, and 500 error handling.
- Expanded `.github/workflows/tests.yml` CI with `ruff`, `bandit`, `pip-audit`, both `pytest` suites, `docker compose config`, and Docker image builds.
- Added `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, and `docs/ARCHITECTURE.md`.

## Baseline History
- `b0ebf34` — Automated regression tests and container build checks in GitHub Actions.
- `658a158` / `cd1224f` — Added proprietary copyright/licensing notice (`LICENSE`) and clarified commercial terms.
- `baeb2c8` — Added Edwards Ventures cover image.
- `f3d8c95` — Initial Edwards Ventures platform, Command Center, Stripe checkout, and Lead Response System.
