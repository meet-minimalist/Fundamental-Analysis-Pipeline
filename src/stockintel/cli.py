"""Command line: ``stockintel --help``.

Module owners add commands in their own ``cli.py`` files (``app = typer.Typer()``); they are
mounted here when the module exists. Shared file: only the integrator edits this file.
"""

from __future__ import annotations

import importlib

import typer
from rich.console import Console
from rich.table import Table

from stockintel.core.config import get_settings, load_yaml
from stockintel.core.logging import setup_logging

app = typer.Typer(help="StockIntel - autonomous fundamental-analysis pipeline", no_args_is_help=True)
db_app = typer.Typer(help="Database commands", no_args_is_help=True)
app.add_typer(db_app, name="db")
console = Console()

# name -> module that defines `app = typer.Typer()`
_SUBCOMMANDS = {
    "exchange": "stockintel.markets.india.exchange_cli",
    "risk": "stockintel.markets.india.risk_cli",
    "xbrl": "stockintel.xbrl.cli",
    "analytics": "stockintel.analytics.cli",
    "business": "stockintel.analytics.business_cli",
    "management": "stockintel.analytics.management_cli",
    "docs": "stockintel.documents.cli",
    "llm": "stockintel.llm.cli",
    "extract": "stockintel.extract.cli",
    "calendar": "stockintel.calendar_engine.cli",
    "score": "stockintel.scoring.cli",
    "report": "stockintel.reports.cli",
    "thirdparty": "stockintel.thirdparty.cli",
    "jobs": "stockintel.jobs.cli",
    "web": "stockintel.api.cli",
}
for _name, _module in _SUBCOMMANDS.items():
    try:
        app.add_typer(importlib.import_module(_module).app, name=_name)
    except ModuleNotFoundError as _exc:
        if _exc.name != _module:
            raise


@app.callback()
def _main(verbose: bool = typer.Option(False, "--verbose", "-v", help="Debug logging")) -> None:
    setup_logging("DEBUG" if verbose else None)


@app.command()
def info() -> None:
    """Show the active configuration."""
    s = get_settings()
    t = Table(show_header=False)
    t.add_row("data_root", str(s.data_root))
    t.add_row("database", s.database.url)
    t.add_row("universe", s.universe.mode)
    pilot = load_yaml("universe").get("companies", [])
    t.add_row("pilot companies", str(len(pilot)))
    t.add_row("llm extract model", load_yaml("llm")["tasks"]["extract"]["model"])
    console.print(t)


@db_app.command("upgrade")
def db_upgrade(revision: str = "head") -> None:
    """Create extensions and apply Alembic migrations."""
    from alembic import command
    from alembic.config import Config

    from stockintel.core.config import REPO_ROOT
    from stockintel.core.db import ensure_extensions

    ensure_extensions()
    command.upgrade(Config(str(REPO_ROOT / "alembic.ini")), revision)
    _ensure_queue_schema()
    console.print("[green]Database is up to date.[/green]")


def _ensure_queue_schema() -> None:
    """Create the Procrastinate job-queue tables once."""
    from sqlalchemy import text

    from stockintel.core.db import get_engine
    from stockintel.jobs.app import get_app

    with get_engine().connect() as conn:
        exists = conn.execute(text("SELECT to_regclass('public.procrastinate_jobs')")).scalar()
    if exists is None:
        app = get_app()
        with app.open():
            app.schema_manager.apply_schema()
        console.print("Job-queue schema created.")


@db_app.command("url")
def db_url() -> None:
    """Print the database URL (starts the embedded server if configured)."""
    from stockintel.core.db import database_url

    console.print(database_url())


@db_app.command("load-universe")
def db_load_universe() -> None:
    """Insert the pilot companies from config/universe.yaml."""
    from stockintel.core.db import session_scope
    from stockintel.core.universe import load_pilot_universe

    with session_scope() as s:
        n = load_pilot_universe(s)
    console.print(f"[green]{n} pilot companies loaded.[/green]")


if __name__ == "__main__":
    app()
