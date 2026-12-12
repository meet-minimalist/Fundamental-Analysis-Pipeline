"""Shared test setup.

* Tests run with a temporary DATA_ROOT, so they never touch real data.
* ``@pytest.mark.db`` tests use the embedded PostgreSQL in a separate test database
  (``stockintel_test``), created and migrated once per session.
* Put saved real samples under ``tests/fixtures/<area>/``; load with ``fixture_path(...)``.
"""

from __future__ import annotations

import os

# Tests must not depend on machine-specific config/*.local.yaml files.
os.environ["STOCKINTEL_NO_LOCAL_CONFIG"] = "1"

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_path(*parts: str) -> Path:
    return FIXTURES.joinpath(*parts)


@pytest.fixture(autouse=True)
def _tmp_data_root(tmp_path, monkeypatch):
    """Each test gets its own DATA_ROOT (except db tests, which need the shared server)."""
    from stockintel.core import config

    monkeypatch.setenv("STOCKINTEL_APP__DATA_ROOT", str(tmp_path / "data"))
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


@pytest.fixture(scope="session")
def db_engine():
    """Engine for a fresh test database on the embedded server (or STOCKINTEL_TEST_DATABASE_URL).

    Each pytest process gets its own database ``stockintel_test_<pid>`` (dropped at the end),
    so parallel test runs never interfere.
    """
    import os

    from sqlalchemy import create_engine, text

    from stockintel.core.models import Base

    url = os.environ.get("STOCKINTEL_TEST_DATABASE_URL")
    srv = db_name = None
    if not url:
        import pgserver

        from stockintel.core.config import REPO_ROOT

        pgdata = REPO_ROOT / "data" / "pgdata"
        pgdata.mkdir(parents=True, exist_ok=True)
        srv = pgserver.get_server(str(pgdata), cleanup_mode=None)
        db_name = f"stockintel_test_{os.getpid()}"
        srv.psql(f"DROP DATABASE IF EXISTS {db_name};")
        srv.psql(f"CREATE DATABASE {db_name};")
        base = srv.get_uri().rpartition("/")[0]
        url = base.replace("postgresql://", "postgresql+psycopg://", 1) + f"/{db_name}"
    engine = create_engine(url, future=True)
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()
    if srv is not None:
        srv.psql(f"DROP DATABASE IF EXISTS {db_name};")


@pytest.fixture
def db_session(db_engine):
    """A session whose changes are rolled back after the test."""
    from sqlalchemy.orm import Session

    conn = db_engine.connect()
    trans = conn.begin()
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    trans.rollback()
    conn.close()
