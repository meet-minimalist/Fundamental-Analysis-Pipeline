"""``stockintel report ...`` - company reports, pilot reports, weekly digest, alerts."""

from __future__ import annotations

import json
from datetime import date

import typer
from rich.console import Console

app = typer.Typer(help="Company reports (Markdown + PDF), weekly digest, alerts", no_args_is_help=True)
console = Console()


def _as_of(value: str | None) -> date:
    return date.fromisoformat(value) if value else date.today()


@app.command("company")
def company_cmd(isin: str = typer.Option(..., "--isin", help="Company ISIN"),
                as_of: str = typer.Option(None, help="Date YYYY-MM-DD (default today)"),
                no_llm: bool = typer.Option(False, help="Do not call the LLM (narrative pending)")) -> None:
    """Build one company report."""
    from stockintel.reports.service import build_company_report

    console.print_json(json.dumps(build_company_report(isin, _as_of(as_of), use_llm=not no_llm), default=str))


@app.command("pilot")
def pilot_cmd(as_of: str = typer.Option(None, help="Date YYYY-MM-DD (default today)"),
              no_llm: bool = typer.Option(False, help="Do not call the LLM (narrative pending)")) -> None:
    """Build reports for all pilot companies."""
    from stockintel.reports.service import build_reports

    res = build_reports(_as_of(as_of), use_llm=not no_llm)
    console.print(f"Built {res['built']} reports; errors: {len(res['errors'])}")
    for isin, err in res["errors"].items():
        console.print(f"[red]{isin}[/red]: {err}")


@app.command("digest")
def digest_cmd(as_of: str = typer.Option(None, help="Date YYYY-MM-DD (default today)")) -> None:
    """Build the weekly digest."""
    from stockintel.reports.service import build_weekly_digest

    console.print_json(json.dumps(build_weekly_digest(_as_of(as_of)), default=str))


@app.command("alerts")
def alerts_cmd(as_of: str = typer.Option(None, help="Date YYYY-MM-DD (default today)"),
               days: int = typer.Option(1, help="Window in days")) -> None:
    """Build the alerts page."""
    from stockintel.reports.service import build_alerts

    console.print_json(json.dumps(build_alerts(_as_of(as_of), days), default=str))
