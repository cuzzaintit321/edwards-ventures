# Security Policy

## Supported Scope

Security updates apply to the `main` branch of this repository, covering both the primary Edwards Ventures web application (`app/`) and the Lead Response System service (`lead-response-business/`).

## Reporting a Vulnerability

Please **do not** open a public GitHub issue or pull request for suspected security vulnerabilities.

Instead, report security findings privately through one of the following channels:
- **GitHub Private Vulnerability Reporting**: Use the repository's **Security -> Advisories -> Report a vulnerability** workflow if enabled.
- **Maintainer Contact**: Reach out via [jasonpauledwards.com](https://jasonpauledwards.com/) with:
  - A clear description of the issue and affected endpoint or component
  - Steps to reproduce safely without exploiting live systems
  - Potential impact and suggested remediation, if known

## Security Controls in This Repository

- **Fail-Closed Authentication**: Private operational routes (`/command*` and `/dashboard`, `/leads/*`) require configured non-placeholder credentials and HMAC secrets and fail closed with HTTP `503` when misconfigured.
- **CSRF & Origin Protection**: Private state-changing forms require timed, user-bound HMAC-SHA256 tokens; public `POST` endpoints validate browser `Origin` and `Sec-Fetch-Site` headers.
- **Rate Limiting**: In-memory sliding-window limiters throttle failed admin authentication attempts, checkout session creation, webhook bursts, and public inquiry submissions.
- **SQLite Safety**: Parameterized SQL queries only (no dynamic query string formatting), `WAL` mode, foreign keys, and `busy_timeout=20000`.
- **Stripe Verification**: Checkout webhooks validate Stripe signatures, enforce a 1 MiB body limit, re-fetch session state directly from Stripe before recording payment, and enforce expected amount (`$375.00 USD`) and product metadata.
- **Container Hardening**: Non-root `appuser` (`UID 10001`), `read_only: true` root filesystem, `cap_drop: ALL`, `no-new-privileges:true`, bounded `/tmp` tmpfs, and localhost-only port bindings by default.

## Production Deployment Expectations

This software is bound to `127.0.0.1` by default for SSH-tunneled local evaluation. Before exposing any endpoint publicly:
1. Terminate HTTPS/TLS in front of the service (HTTP Basic authentication must never be transmitted over plain HTTP).
2. Generate unique cryptographically random values for `COMMAND_PASSWORD`, `COMMAND_CSRF_SECRET`, `ADMIN_PASSWORD`, and `APP_SECRET`.
3. Set `TRUST_PROXY_HEADERS=1` only when traffic arrives strictly through a trusted reverse proxy that overwrites `X-Forwarded-For` and `X-Forwarded-Proto`.
4. Configure encrypted off-host backups, privacy/retention disclosures, and log monitoring.
