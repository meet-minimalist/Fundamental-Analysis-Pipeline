"""``stockintel calendar ...`` - expected filings of deep-tier / pilot / watchlist companies."""

from __future__ import annotations

import json
from datetime import date, timedelta

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="Filing calendar: build, refresh, show expected filings.", no_args_is_help=True)
console = Console()


def _isins(isin: list[str] | None) -> list[str] | None:
    return [i.strip().upper() for i in isin] if isin else None


@app.command()
def build(
    isin: list[str] | None = typer.Option(None, "--isin", help="Only these companies (repeat the option)"),
    history_years: int | None = typer.Option(None, "--history-years", help="Default: settings universe.history_years"),
) -> None:
    """Create expected events for each target company and fiscal quarter, then match what is stored."""
    from stockintel.calendar_engine import engine
    from stockintel.core.db import session_scope

    with session_scope() as s:
        out = engine.refresh(s, isins=_isins(isin), history_years=history_years)
        counts = engine.status_counts(s)
    console.print_json(json.dumps({**out, "status_counts": counts}, default=str))


@app.command()
def refresh(
    isin: list[str] | None = typer.Option(None, "--isin"),
    fetch: bool = typer.Option(True, "--fetch/--no-fetch", help="Read the NSE/BSE event calendars first"),
    days_back: int = typer.Option(7, "--days-back"),
    days_ahead: int = typer.Option(45, "--days-ahead"),
) -> None:
    """Read exchange event calendars (optional) and update statuses."""
    from stockintel.jobs import flows

    out = flows.refresh_calendar(isins=_isins(isin), fetch=fetch, days_back=days_back, days_ahead=days_ahead)
    console.print_json(json.dumps(out, default=str))


@app.command()
def show(
    days: int = typer.Option(14, "--days", help="Due or scheduled within this many days"),
    status: list[str] | None = typer.Option(None, "--status", help="expected | announced | received | processed | overdue"),
    no_overdue: bool = typer.Option(False, "--no-overdue", help="Do not list overdue rows"),
    limit: int = typer.Option(200, "--limit"),
) -> None:
    """List filings due soon (and overdue ones)."""
    from stockintel.calendar_engine import engine
    from stockintel.core.db import session_scope

    with session_scope() as s:
        rows = engine.upcoming(s, days=days, statuses=status, include_overdue=not no_overdue)
        counts = engine.status_counts(s)
    table = Table("due", "scheduled", "status", "event", "period", "company", "notes")
    for ev, comp in rows[:limit]:
        table.add_row(str(ev.due_date or ""), str(ev.scheduled_date or ""), ev.status, ev.event_type,
                      str(ev.period_end), f"{comp.primary_symbol or ''} {comp.name[:30]}", (ev.notes or "")[:50])
    console.print(table)
    console.print(f"{len(rows)} rows (window {date.today()} .. {date.today() + timedelta(days=days)}). "
                  f"All statuses: {counts}")
