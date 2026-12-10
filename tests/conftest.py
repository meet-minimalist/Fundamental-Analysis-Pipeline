"""Shared test setup.

* Tests run with a temporary DATA_ROOT, so they never touch real data.
* ``@pytest.mark.db`` tests use the embedded PostgreSQL in a separate test database
  (``stockintel_test``), created and migrated once per session.
* Put saved real samples under ``tests/fixtures/<area>/``; load with ``fixture_path(...)``.
"""

from __future__ import annotations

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
    """Engine for a migrated test database on the embedded server (or STOCKINTEL_TEST_DATABASE_URL)."""
    import os

    from sqlalchemy import create_engine, text

    from stockintel.core.models import Base

    url = os.environ.get("STOCKINTEL_TEST_DATABASE_URL")
    if not url:
        import pgserver

        from stockintel.core.config import REPO_ROOT

        pgdata = REPO_ROOT / "data" / "pgdata"
        pgdata.mkdir(parents=True, exist_ok=True)
        srv = pgserver.get_server(str(pgdata), cleanup_mode=None)
        if "(1 row)" not in srv.psql("SELECT 1 FROM pg_database WHERE datname = 'stockintel_test';"):
            srv.psql("CREATE DATABASE stockintel_test;")
        base = srv.get_uri().rpartition("/")[0]
        url = base.replace("postgresql://", "postgresql+psycopg://", 1) + "/stockintel_test"
    engine = create_engine(url, future=True)
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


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
