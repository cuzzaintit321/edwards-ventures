"""Edwards Ventures public website, Command Center, and Stripe pilot checkout."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.checkout import init_checkout_db
from app.checkout import router as checkout_router
from app.command_center import db as command_db
from app.command_center import init_command_db
from app.command_center import router as command_router
from app.core import apply_security_headers, configure_logging, safe_env_url

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent.parent

PRODUCTS = [
    {
        "category": "AI automation",
        "description": "Human-reviewed lead response, support triage, and meeting brief workflows.",
        "name": "FlowForge AI",
        "status": "Prototype",
        "url": "https://github.com/cuzzaintit321/flowforge-ai-business",
    },
    {
        "category": "Professional services",
        "description": (
            "Web development, workflow automation, Linux systems, and operations consulting."
        ),
        "name": "Edwards Technology & Operations",
        "status": "Prototype",
        "url": "https://github.com/cuzzaintit321/edwards-technology-operations",
    },
    {
        "category": "Virtualization & Education",
        "description": (
            "Local-first Linux learning labs, QEMU/KVM virtual machines, infrastructure maps, "
            "and hands-on engineering challenges."
        ),
        "name": "GENESIS Virtual Linux Lab",
        "status": "Prototype",
        "url": "https://github.com/cuzzaintit321/genesis-virtual-linux-lab",
    },
    {
        "category": "Infrastructure Engineering",
        "description": (
            "A Linux digital twin project exploring infrastructure modeling, system "
            "visibility, and operational experimentation."
        ),
        "name": "GODMODE Linux Digital Twin",
        "status": "Development",
        "url": "https://github.com/cuzzaintit321/godmode-linux-digital-twin",
    },
    {
        "category": "Linux Intelligence",
        "description": (
            "A Linux intelligence platform focused on systems management, infrastructure "
            "visibility, and automation."
        ),
        "name": "OVERLORD Linux Intelligence",
        "status": "Development",
        "url": "https://github.com/cuzzaintit321/overlord-linux-intelligence",
    },
    {
        "category": "Career Technology",
        "description": (
            "A job application tracking platform for organizing opportunities, applications, "
            "and career-search activity."
        ),
        "name": "RolePilot",
        "status": "Prototype",
        "url": "https://github.com/cuzzaintit321/rolepilot",
    },
]


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize logging and SQLite schemas on startup."""
    configure_logging()
    init_command_db()
    init_checkout_db()
    logger.info("Edwards Ventures application started")
    try:
        yield
    finally:
        logger.info("Edwards Ventures application shutting down")


app = FastAPI(title="Edwards Ventures", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


@app.middleware("http")
async def security_headers_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Attach security and cache-control headers to every HTTP response."""
    response = await call_next(request)
    return apply_security_headers(
        request,
        response,
        sensitive_prefixes=("/command", "/checkout", "/stripe"),
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log unhandled errors server-side and return a generic 500 without stack traces."""
    logger.exception("Unhandled error path=%s", request.url.path, exc_info=exc)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


@app.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    """Render the public Edwards Ventures portfolio homepage."""
    lead_response_url = safe_env_url("LEAD_RESPONSE_URL", "http://localhost:8150/")
    return templates.TemplateResponse(
        request,
        "index.html",
        {"products": PRODUCTS, "lead_response_url": lead_response_url},
    )


@app.get("/health")
def health() -> Response:
    """Verify application and SQLite database readiness."""
    try:
        with command_db() as conn:
            conn.execute("SELECT 1").fetchone()
    except (sqlite3.Error, OSError):
        logger.exception("Database health probe failed")
        return JSONResponse({"status": "error"}, status_code=503)
    return JSONResponse({"status": "ok"})


app.include_router(command_router)
app.include_router(checkout_router)
