"""Health check."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter
from sqlalchemy import text

from stockintel import __version__
from stockintel.api.deps import SessionDep
from stockintel.api.schemas import HealthOut
from stockintel.core.logging import get_logger

log = get_logger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthOut)
def health(session: SessionDep) -> HealthOut:
    try:
        session.execute(text("SELECT 1"))
        database = "ok"
    except Exception as exc:  # report, do not fail
        log.warning("Health check: database error %s", exc)
        session.rollback()
        database = f"error: {type(exc).__name__}"
    return HealthOut(
        status="ok" if database == "ok" else "degraded",
        database=database,
        time=datetime.now(UTC),
        version=__version__,
    )
