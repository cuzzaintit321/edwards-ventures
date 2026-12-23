# Architecture Overview

## Repository Layout

The repository contains two independent FastAPI web applications designed to run side-by-side in Docker Compose on localhost-bound ports:

```text
edwards-ventures/
├── app/                          # Primary Edwards Ventures web service (port 8140 -> 8000)
│   ├── main.py                   # App factory, lifespan, middleware, /, /health
│   ├── core.py                   # Shared SQLite WAL helpers, rate limiter, URL/email/CSRF/header utils
│   ├── command_center.py         # Authenticated /command* dashboard and SQLite CRUD
│   ├── checkout.py               # Stripe-hosted pilot checkout (/checkout*) and /stripe/webhook
│   ├── static/                   # CSS and hero imagery
│   └── templates/                # Jinja2 HTML templates (no client-side JS)
├── lead-response-business/       # Standalone Lead Response System service (port 8150 -> 8000)
│   ├── app/                      # Self-contained FastAPI app, templates, static CSS
│   ├── tests/                    # Service-specific unit & security tests
│   ├── Dockerfile & docker-compose.yml
│   └── docs/                     # Pilot offer & launch checklist
├── docs/                         # Architecture, validation plan, and business roadmap
└── tests/                        # Root application unit, integration, and security tests
```

## Component & Request Flow

```mermaid
flowchart TD
    Client["Browser or Client (HTTPS Proxy or SSH Tunnel)"] --> MainApp["Root App (FastAPI :8000)"]
    Client --> LeadApp["Lead Response System (FastAPI :8000)"]
    MainApp -->|"GET / , /health"| VenturesDB["SQLite WAL (/data/ventures.db)"]
    MainApp -->|"HTTP Basic + Rate Limit + Timed CSRF (/command*)"| VenturesDB
    MainApp -->|"Origin Check + Rate Limit (/checkout/start)"| StripeAPI["Stripe Checkout API"]
    StripeAPI -->|"Signed Webhook (/stripe/webhook)"| MainApp
    LeadApp -->|"Origin Check + Rate Limit + Honeypot (/inquire)"| LeadsDB["SQLite WAL (/data/leads.sqlite3)"]
    LeadApp -->|"HTTP Basic + Timed CSRF (/dashboard, /leads/*)"| LeadsDB
```

## Data Persistence & SQLite Lifecycle

Both services use SQLite configured with:
- `PRAGMA journal_mode = WAL` for concurrent reads during writes
- `PRAGMA busy_timeout = 20000` to handle transient lock contention
- `PRAGMA foreign_keys = ON` and `PRAGMA synchronous = NORMAL`
- Context-managed connections (`commit()` on success, `rollback()` on exception, `close()` in `finally`)

### Root Service Database (`ventures.db`)
- `businesses`: tracked venture entries (`name` unique, `stage`, `website`, `notes`)
- `leads`: internal Command Center lead records (`name`, `email`, `company`, `interest`, `status`, `notes`)
- `projects`: project tracker (`name`, `business`, `status`, `notes`)
- `transactions`: manual financial ledger (`kind` in `'Revenue' | 'Expense'`, `amount_cents >= 0`)
- `checkout_payments`: verified Stripe Checkout sessions (`session_id` primary key for idempotency)

### Lead Response Service Database (`leads.sqlite3`)
- `leads`: inbound inquiries (`name`, `email`, `company`, `service`, `message`, `status`, `draft`, `draft_mode`)

## Security Boundaries

- **Authentication**: Admin endpoints fail closed (`503`) if credentials or signing secrets are missing or set to placeholder values. Constant-time UTF-8 comparisons prevent timing leaks and encoding crashes.
- **CSRF & Origin Validation**: Admin forms embed timed (`8h`) HMAC-SHA256 tokens bound to action/user or lead ID. Public `POST` endpoints validate `Sec-Fetch-Site` and `Origin` headers when supplied by browsers.
- **Security Headers**: Responses set `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, strict `Content-Security-Policy` (`script-src 'none'`), and `Cache-Control: no-store` on private/checkout paths.
- **Container Isolation**: Both Docker Compose definitions run non-root (`UID 10001`), drop all Linux capabilities (`cap_drop: ALL`), enable `no-new-privileges:true`, mount a read-only root filesystem with a restricted `/tmp` tmpfs, and expose ports only on `127.0.0.1`.

## Backup and Recovery

Because databases run in SQLite `WAL` mode inside Docker named volumes (`ventures_data` and `lead_data`), perform online backups using SQLite's `.backup` API rather than copying raw files mid-write:

```bash
# Backup ventures.db safely from the running volume to the host
docker compose exec website python -c \
  "import sqlite3; src=sqlite3.connect('/data/ventures.db'); dst=sqlite3.connect('/tmp/ventures.bak'); src.backup(dst); dst.close(); src.close()"
docker compose cp website:/tmp/ventures.bak ./ventures.bak
docker compose exec website rm -f /tmp/ventures.bak
```

Or stop the container cleanly (`docker compose stop`) before archiving the volume directory. Test restore procedures by mounting the backup into a staging volume and verifying `GET /health` returns `{"status": "ok"}`.
