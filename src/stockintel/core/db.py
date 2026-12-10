"""Database engine and sessions.

``database.url: embedded`` (the pilot default) runs a local PostgreSQL 16 + pgvector from the
``pgserver`` package, with its data in ``DATA_ROOT/pgdata``. No Docker is needed. The server
keeps running after the Python process ends, so workers and the website share it.
For production, set ``database.url`` to a normal PostgreSQL URL (Docker Compose service).
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from stockintel.core.config import get_settings
from stockintel.core.logging import get_logger

log = get_logger(__name__)

EMBEDDED = "embedded"
DB_NAME = "stockintel"


def _embedded_server():
    import pgserver  # dev/pilot dependency

    pgdata = get_settings().data_root / "pgdata"
    pgdata.mkdir(parents=True, exist_ok=True)
    return pgserver.get_server(str(pgdata), cleanup_mode=None)


@functools.cache
def database_url() -> str:
    """SQLAlchemy URL (``postgresql+psycopg://...``). Starts the embedded server when needed."""
    url = get_settings().database.url
    if url != EMBEDDED:
        return url
    srv = _embedded_server()
    exists = srv.psql(f"SELECT 1 FROM pg_database WHERE datname = '{DB_NAME}';")
    if "(1 row)" not in exists:
        srv.psql(f"CREATE DATABASE {DB_NAME};")
        log.info("Created embedded database %s", DB_NAME)
    uri = srv.get_uri()  # postgresql://postgres:@127.0.0.1:<port>/postgres
    base, _, _ = uri.rpartition("/")
    return base.replace("postgresql://", "postgresql+psycopg://", 1) + f"/{DB_NAME}"


def libpq_conninfo() -> str:
    """Plain libpq URL (for psycopg / Procrastinate)."""
    return database_url().replace("postgresql+psycopg://", "postgresql://", 1)


@functools.cache
def get_engine() -> Engine:
    return create_engine(
        database_url(),
        pool_pre_ping=True,
        pool_size=get_settings().database.pool_size,
        future=True,
    )


@functools.cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextlib.contextmanager
def session_scope() -> Iterator[Session]:
    """``with session_scope() as s: ...`` - commits on success, rolls back on error."""
    session = _session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def ensure_extensions(engine: Engine | None = None) -> None:
    engine = engine or get_engine()
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    try:  # optional: fuzzy text search (not in every PostgreSQL build, e.g. pgserver)
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    except Exception:
        log.info("pg_trgm extension not available; fuzzy matching uses rapidfuzz in Python")
