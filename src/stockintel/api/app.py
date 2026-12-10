"""FastAPI application: JSON API under ``/api`` and the React site (``web/dist``) at ``/``.

Run it with ``stockintel web serve`` (binds 127.0.0.1 by default). Personal research tool.
Not investment advice.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from stockintel import __version__
from stockintel.api.routers import (
    calendar,
    companies,
    filings,
    flags,
    health,
    home,
    meta,
    pipeline,
    reports,
    settings,
)
from stockintel.core.config import REPO_ROOT
from stockintel.core.logging import get_logger

log = get_logger(__name__)

API_PREFIX = "/api"
# Only the Vite dev server may call the API from another origin.
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


def default_dist_dir() -> Path:
    """``web/dist`` of the repository (override with the environment variable STOCKINTEL_WEB_DIST)."""
    env = os.environ.get("STOCKINTEL_WEB_DIST")
    return Path(env) if env else REPO_ROOT / "web" / "dist"


def create_app(static_dir: Path | None = None) -> FastAPI:
    app = FastAPI(
        title="StockIntel",
        version=__version__,
        description="Personal research tool. Not investment advice.",
        docs_url=f"{API_PREFIX}/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=f"{API_PREFIX}/docs/oauth2-redirect",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=DEV_ORIGINS,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    for module in (health, meta, home, companies, calendar, filings, flags, reports, pipeline, settings):
        app.include_router(module.router, prefix=API_PREFIX)

    dist = (static_dir or default_dist_dir()).resolve()
    if (dist / "index.html").is_file():
        _mount_spa(app, dist)
    else:
        log.info("No built website at %s; serving the API only (run npm run build in web/)", dist)
    return app


def _mount_spa(app: FastAPI, dist: Path) -> None:
    """Serve the built React app; unknown non-API paths return index.html (client-side routing)."""
    index = dist / "index.html"
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        if full_path:
            candidate = (dist / full_path).resolve()
            if candidate.is_relative_to(dist) and candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
