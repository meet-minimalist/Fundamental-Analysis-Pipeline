"""Database engine and sessions.

``database.url: embedded`` (the pilot default) runs a local PostgreSQL 16 + pgvector from the
``pgserver`` package, with its data in ``DATA_ROOT/pgdata``. No Docker is needed. The server
keeps running after the Python process ends, so workers and the website share it.
For production, set ``database.url`` to a normal PostgreSQL URL (Docker Compose service).
"""

from __future__ import annotations

import contextlib
import functools
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from stockintel.core.config import get_settings
from stockintel.core.logging import get_logger

log = get_logger(__name__)

EMBEDDED = "embedded"
RECOVERY_PORT = 55432  # port for the short crash-recovery start (never the normal port)
DB_NAME = "stockintel"


def _pg_bin(name: str) -> Path:
    import pgserver

    exe = name + (".exe" if sys.platform == "win32" else "")
    return Path(pgserver.__file__).parent / "pginstall" / "bin" / exe


def _postmaster_alive(pgdata: Path) -> bool:
    pid_file = pgdata / "postmaster.pid"
    if not pid_file.exists():
        return False
    try:
        import psutil

        return psutil.pid_exists(int(pid_file.read_text().splitlines()[0]))
    except (ValueError, IndexError, OSError):
        return False


def recover_embedded(pgdata: Path) -> bool:
    """Finish crash recovery after a power cut or forced restart. Returns True when it ran.

    pgserver writes the server log to ``pgdata/log``. After an unclean stop, PostgreSQL checks every
    file in the data folder, and on Windows the open log file blocks it ("sharing violation"), so the
    start hangs. Here the server starts once with the log outside the data folder, finishes the
    recovery, and stops cleanly. Then pgserver can start it as usual.
    """
    if not (pgdata / "PG_VERSION").exists() or _postmaster_alive(pgdata):
        return False
    try:
        out = subprocess.run([str(_pg_bin("pg_controldata")), "-D", str(pgdata)], capture_output=True,
                             text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("pg_controldata failed: %s", exc)
        return False
    state = next((ln.split(":", 1)[1].strip() for ln in out.splitlines() if "cluster state" in ln), "")
    if state in ("", "shut down", "shut down in recovery"):
        return False
    logdir = pgdata.parent / "pglog"
    logdir.mkdir(exist_ok=True)
    log.warning("Database was not shut down cleanly (state: %s); running recovery", state)
    ctl = str(_pg_bin("pg_ctl"))
    subprocess.run([ctl, "-D", str(pgdata), "-w", "-t", "600", "-o", f"-h 127.0.0.1 -p {RECOVERY_PORT}",  # own port: no client connects during recovery
                    "-l", str(logdir / "recovery.log"), "start"], check=False, timeout=660,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run([ctl, "-D", str(pgdata), "-w", "-t", "300", "stop", "-m", "fast"], check=False, timeout=360,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log.info("Database recovery finished")
    return True


def _embedded_server():
    import pgserver  # dev/pilot dependency

    pgdata = get_settings().data_root / "pgdata"
    pgdata.mkdir(parents=True, exist_ok=True)
    recover_embedded(pgdata)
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
