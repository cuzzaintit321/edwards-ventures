# Contributing to Edwards Ventures

Thank you for your interest in improving Edwards Ventures.

## Licensing Notice

This repository is published under a proprietary all-rights-reserved notice (`LICENSE`). Public visibility does not grant an open-source license. Before submitting code or proposing external use, please review [LICENSE](LICENSE) and contact the copyright holder via [jasonpauledwards.com](https://jasonpauledwards.com/) if commercial licensing or contribution agreements are required.

## Development Setup

1. Create an isolated virtual environment and install dependencies:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt pytest httpx ruff bandit pip-audit
```

2. Create a local `.env` from `.env.example` (never commit `.env` or any credentials):

```bash
cp .env.example .env
```

3. Run all verification checks before opening a pull request:

```bash
ruff check .
bandit -r app lead-response-business/app
pip-audit -r requirements.txt
pip-audit -r lead-response-business/requirements.txt
pytest -q tests
(cd lead-response-business && pytest -q tests)
docker compose config -q
(cd lead-response-business && docker compose config -q)
```

## Pull Request Guidelines

- Keep changes focused and backwards compatible unless a security fix requires stricter validation.
- Include unit, integration, or security regression tests for any behavior or endpoint changes.
- Ensure `ruff`, `bandit`, `pytest`, and Docker Compose configuration checks pass cleanly.
- Never commit secrets, `.env` files, database files, or backup snapshots.
- Do not add automatic deployment steps to GitHub Actions workflows without explicit maintainer approval.
