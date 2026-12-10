"""CLI: ``stockintel analytics compute --isin X | --pilot``."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="Financial analytics (ratios, growth, forensic, valuation, ownership)", no_args_is_help=True)
console = Console()


@app.command("compute")
def compute_cmd(
    isin: list[str] = typer.Option(None, "--isin", help="ISIN (repeat for more)"),  # noqa: B008
    pilot: bool = typer.Option(False, "--pilot", help="All pilot companies (config/universe.yaml)"),  # noqa: B008
    dry_run: bool = typer.Option(False, "--dry-run", help="Compute but do not save"),  # noqa: B008
) -> None:
    """Compute metrics, save them and show coverage."""
    from stockintel.analytics.fin_service import compute_all

    isins = list(isin or [])
    if pilot:
        from stockintel.core.universe import pilot_entries

        isins += [e["isin"] for e in pilot_entries()]
    if not isins:
        raise typer.BadParameter("Give --isin or --pilot")
    summary = compute_all(isins, save=not dry_run)
    console.print(f"companies with metrics: {summary['companies']}, records: {summary['records']}")
    t = Table("metric", "companies with value")
    for name, n in summary["coverage"].items():
        t.add_row(name, str(n))
    console.print(t)
    for k, v in summary["errors"].items():
        console.print(f"[red]{k}: {v}[/red]")
