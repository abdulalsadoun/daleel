"""Daleel — publish a service once, correctly, everywhere.

App factory + minimal API surface. Route modules for the full UI
(setup wizard, settings, dashboard) hang off this.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .db import init_db
from .providers import PROVIDERS
from .routes import drift, instances, setup_auth, stream_events, targets_services

log = logging.getLogger("daleel")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.secret_key == "change-me-daleel-dev-key":
        log.warning(
            "DALEEL_SECRET_KEY is unset — stored credentials are encrypted "
            "with a well-known default key. Set it before real use."
        )
    await init_db()
    log.info("Registered providers: %s", ", ".join(sorted(PROVIDERS)))
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Daleel", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src https://fonts.gstatic.com; "
            "img-src 'self' data:; "
            "connect-src 'self' https://api.github.com; "
            "frame-ancestors 'none'",
        )
        return resp

    @app.get("/api/health")
    async def health() -> dict:
        return {"status": "ok", "providers": sorted(PROVIDERS)}

    app.include_router(setup_auth.router)
    app.include_router(instances.router)
    app.include_router(targets_services.router)
    app.include_router(drift.router)
    app.include_router(stream_events.router)

    static_dir = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(static_dir / "index.html")

    return app


app = create_app()
