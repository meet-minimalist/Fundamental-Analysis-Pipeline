"""CLI: ``stockintel xbrl parse <file> [--save --isin X]``."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="Exchange XBRL parsing (results, shareholding, governance)", no_args_is_help=True)
console = Console()


@app.command("parse")
def parse_cmd(
    file: Path = typer.Argument(..., exists=True, readable=True, help="XBRL instance file"),  # noqa: B008
    save: bool = typer.Option(False, "--save", help="Save the records to the database"),  # noqa: B008
    isin: str | None = typer.Option(None, "--isin", help="ISIN (needed when the file has none)"),  # noqa: B008
    kind: str = typer.Option("auto", "--kind", help="auto | results | shareholding | governance"),  # noqa: B008
    source_url: str | None = typer.Option(None, "--url", help="Source URL to record"),  # noqa: B008
    show: int = typer.Option(25, "--show", help="Number of records to print"),  # noqa: B008
) -> None:
    """Parse one XBRL file; with --save also write it to the database."""
    from stockintel.xbrl.service import parse_and_save

    summary = parse_and_save(file, isin, source_url, kind=kind, save=save)
    console.print(summary.as_dict())
    if summary.kind == "governance":
        t = Table("name", "DIN", "role", "category", "since")
        for r in summary.roles[:show]:
            t.add_row(r.person.name, r.person.din or "", r.role, r.category or "", str(r.start_date or ""))
        console.print(t)
    elif summary.kind == "results" and show:
        from stockintel.xbrl.parser import parse_results

        res = parse_results(file, isin=isin)
        t = Table("statement", "period", "line item", "dimension", "value", "unit")
        for f in [f for f in res.facts if not f.line_item.startswith("raw:")][:show]:
            t.add_row(f.statement, f"{f.period_type} {f.period_end}", f.line_item, f.dimension[:30], str(f.value), f.unit)
        console.print(t)
    for w in summary.warnings[:20]:
        console.print(f"[yellow]warning:[/yellow] {w}")
