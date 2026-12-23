![Edwards Ventures Cover](cover-photo.png)

# Edwards Ventures (working name)

[![CI](https://github.com/cuzzaintit321/edwards-ventures/actions/workflows/tests.yml/badge.svg)](https://github.com/cuzzaintit321/edwards-ventures/actions/workflows/tests.yml)

A **prototype venture-studio website** and portfolio for independently developed business software, accompanied by a private operational Command Center, a Stripe-hosted pilot checkout flow, and a standalone Lead Response System sub-application (`lead-response-business/`). This is a software artifact, not proof of an incorporated company or paying customers.

## Engineering overview

A venture-studio prototype with three distinct boundaries: public project discovery, an authenticated command center, and a pilot checkout/lead-response workflow. Each boundary has different operational requirements; the prototype does not establish incorporation, customers or revenue.

**Source map**

- [`app`](app) — Portfolio and command center.
- [`lead-response-business`](lead-response-business) — Standalone lead-response application.
- [`docs`](docs) — Architecture and operating notes.
- [`tests`](tests) — Regression tests.

## Implemented Components

- **Public Portfolio (`app/main.py`)**: Venture showcase (`GET /`) and SQLite-backed health check (`GET /health`).
- **Private Command Center (`app/command_center.py`)**: Protected operational dashboard (`GET /command`) and authenticated form handlers (`POST /command/businesses`, `POST /command/leads`, `POST /command/projects`, `POST /command/transactions`, `POST /command/status`) using HTTP Basic auth, brute-force rate limiting, and timed HMAC CSRF tokens.
- **Stripe Pilot Checkout (`app/checkout.py`)**: Fixed-scope pilot checkout preview and Stripe-hosted Checkout launcher (`GET /checkout`, `POST /checkout/start`, `GET /checkout/success`) plus signature-verified webhook ingestion (`POST /stripe/webhook`) with idempotent SQLite payment logging.
- **Lead Response System (`lead-response-business/`)**: Standalone FastAPI service providing a public inquiry form (`GET /`, `POST /inquire`, `GET /thanks`), private lead-management dashboard (`GET /dashboard`, `POST /leads/{lead_id}/draft`, `POST /leads/{lead_id}/status`), and database-probing `GET /health`.

### Current Portfolio Entries
- [FlowForge AI](https://github.com/cuzzaintit321/flowforge-ai-business): AI-assisted business workflow prototype.
- [Edwards Technology & Operations](https://github.com/cuzzaintit321/edwards-technology-operations): Technology consulting and operations web prototype.
- [GENESIS Virtual Linux Lab](https://github.com/cuzzaintit321/genesis-virtual-linux-lab): Local-first Linux learning labs and QEMU/KVM challenges.
- [GODMODE Linux Digital Twin](https://github.com/cuzzaintit321/godmode-linux-digital-twin): Linux digital twin infrastructure modeling prototype.
- [OVERLORD Linux Intelligence](https://github.com/cuzzaintit321/overlord-linux-intelligence): Linux systems management and automation prototype.
- [RolePilot](https://github.com/cuzzaintit321/rolepilot): Career-search and job application tracking prototype.

## Quick Start (Docker Compose)

1. Create a local `.env` file from the template and generate strong secrets:

```bash
cp .env.example .env
python3 - <<'PY'
from pathlib import Path
import secrets
p = Path('.env')
text = (
    p.read_text()
    .replace('CHANGE_TO_A_LONG_UNIQUE_PASSWORD', secrets.token_urlsafe(24))
    .replace('CHANGE_TO_A_RANDOM_CSRF_SECRET', secrets.token_urlsafe(32))
)
p.write_text(text)
p.chmod(0o600)
PY
```

2. Validate and start the container:

```bash
docker compose config -q
docker compose up -d --build
```

3. If running on a remote host, tunnel the localhost-bound port over SSH:

```bash
ssh -N -L 8140:127.0.0.1:8140 <remote-host>
```

Browse `http://localhost:8140`. Health endpoint: `/health`. Public deployment requires HTTPS/TLS termination, domain setup, security review, and appropriate business/legal planning.

## Local Python Development

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt pytest httpx ruff bandit pip-audit
export COMMAND_PASSWORD="local-dev-password-change-me-123"
export COMMAND_CSRF_SECRET="local-dev-csrf-secret-change-me-456"
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Run tests and security checks:

```bash
pytest -q tests
(cd lead-response-business && pytest -q tests)
ruff check .
bandit -r app lead-response-business/app
pip-audit -r requirements.txt
pip-audit -r lead-response-business/requirements.txt
```

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `COMMAND_USERNAME` | `admin` | HTTP Basic username for `/command` |
| `COMMAND_PASSWORD` | *(required)* | HTTP Basic password for `/command` (fails closed if unset or placeholder) |
| `COMMAND_CSRF_SECRET` | *(required)* | HMAC secret for timed CSRF tokens on `/command*` |
| `VENTURES_DB_PATH` | `/data/ventures.db` (if `/data` exists) | SQLite database file path |
| `CHECKOUT_BASE_URL` | `http://localhost:8140` | Public base URL used for Stripe Checkout success/cancel redirects |
| `LEAD_RESPONSE_URL` | `http://localhost:8150/` | Target URL for the Lead Response System link on `/` |
| `STRIPE_SECRET_KEY` | *(empty)* | Stripe secret key (`sk_test_...` or `sk_live_...`); preview mode if blank |
| `STRIPE_WEBHOOK_SECRET` | *(empty)* | Stripe webhook signing secret (`whsec_...`) |
| `TRUST_PROXY_HEADERS` | `0` | Set to `1` only behind a trusted reverse proxy (`X-Forwarded-For` / `X-Forwarded-Proto`) |
| `LOG_LEVEL` | `INFO` | Python logging level (`INFO`, `WARNING`, `DEBUG`, etc.) |

See [lead-response-business/README.md](lead-response-business/README.md) and [lead-response-business/.env.example](lead-response-business/.env.example) for the standalone Lead Response System configuration.

## Architecture & Documentation

- [Architecture Overview](docs/ARCHITECTURE.md)
- [Validation Plan](docs/VALIDATION_PLAN.md)
- [Business Roadmap](docs/BUSINESS_ROADMAP.md)
- [Security Policy](SECURITY.md)
- [Contributing Guide](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)

## Goal
Validate one paid service pilot before investing in more product development. See [docs/VALIDATION_PLAN.md](docs/VALIDATION_PLAN.md) and [docs/BUSINESS_ROADMAP.md](docs/BUSINESS_ROADMAP.md).

## Commercial Licensing

Original proprietary material is reserved to Jason Paul Edwards. Commercial use, redistribution, resale and white-label licensing require prior written authorization and agreed licensing fees, except where existing licenses, applicable law or GitHub terms permit otherwise. Third-party materials retain their respective licenses.

For pricing and licensing inquiries, visit [jasonpauledwards.com](https://jasonpauledwards.com/). See [LICENSE](LICENSE) for applicable terms.
