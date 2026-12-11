"""CLI: ``stockintel business run --isin X | --pilot``, ``show --isin X``, ``industry ...``."""

from __future__ import annotations

import json

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="Business modules: profile, M&A, supply chain, customers, order book, capital allocation, "
                       "market position", no_args_is_help=True)
console = Console()


def _isins(isin: list[str] | None, pilot: bool) -> list[str]:
    out = list(isin or [])
    if pilot:
        from stockintel.analytics.business_service import pilot_isins
        from stockintel.core.db import session_scope

        with session_scope() as s:
            out += pilot_isins(s)
    if not out:
        raise typer.BadParameter("Give --isin or --pilot")
    return out


@app.command("run")
def run_cmd(
    isin: list[str] = typer.Option(None, "--isin", help="ISIN (repeat for more)"),  # noqa: B008
    pilot: bool = typer.Option(False, "--pilot", help="All pilot companies"),  # noqa: B008
    no_llm: bool = typer.Option(False, "--no-llm", help="Code-only analytics; do not call the LLM"),  # noqa: B008
    force: bool = typer.Option(False, "--force", help="Run extractors again on documents already read"),  # noqa: B008
    dry_run: bool = typer.Option(False, "--dry-run", help="Compute but do not save metrics"),  # noqa: B008
) -> None:
    """Run extractors (when the LLM is available), compute business metrics and save them."""
    from stockintel.analytics.business_service import run_business

    t = Table("isin", "name", "llm", "metrics", "with value", "seconds")
    for i in _isins(isin, pilot):
        try:
            r = run_business(i, use_llm=not no_llm, save=not dry_run, force=force)
        except Exception as exc:  # keep going with the next company
            console.print(f"[red]{i}: {type(exc).__name__}: {exc}[/red]")
            continue
        t.add_row(i, (r.get("name") or "")[:30], (r.get("llm") or {}).get("status", "-"), str(r.get("metrics", 0)),
                  str(len(r.get("metrics_with_value", []))), str(r.get("seconds", "")))
    console.print(t)


@app.command("show")
def show_cmd(
    isin: str = typer.Option(..., "--isin", help="ISIN"),  # noqa: B008
    as_json: bool = typer.Option(False, "--json", help="Print the full summary as JSON"),  # noqa: B008
) -> None:
    """Compute (without saving) and show the business summary of one company."""
    from stockintel.analytics.business_service import _company, compute_business, jsonable
    from stockintel.core.db import session_scope

    with session_scope() as s:
        company = _company(s, isin)
        if company is None:
            raise typer.BadParameter(f"Unknown ISIN {isin}")
        records, summary = compute_business(s, company)
        name = company.name
    if as_json:
        console.print_json(json.dumps(jsonable({"isin": isin, "name": name, "modules": summary})))
        return
    console.print(f"[bold]{name}[/bold] ({isin})")
    t = Table("metric", "period", "value", "unit / note")
    for r in sorted(records, key=lambda r: (r.metric, r.period_end)):
        note = r.meta.get("reason") or r.meta.get("unit", "")
        t.add_row(r.metric, f"{r.period_end} {r.period_type}", "-" if r.value is None else f"{r.value:,.2f}", str(note))
    console.print(t)
    ob = summary.get("order_book", {})
    console.print(f"order-driven: {ob.get('order_driven')} ({ob.get('reason')})")


@app.command("industry")
def industry_cmd(
    tradestat_year: int = typer.Option(None, "--tradestat-year", help="Fiscal year start, e.g. 2024 = FY 2024-25"),  # noqa: B008
    industry: list[str] = typer.Option(None, "--industry", help="Industry key of the HS table (repeat)"),  # noqa: B008
    amfi: list[str] = typer.Option(None, "--amfi", help="AMFI month YYYY-MM (repeat)"),  # noqa: B008
    ppac: list[str] = typer.Option(None, "--ppac", help="PPAC fiscal year, e.g. 2025-2026 (repeat)"),  # noqa: B008
    dry_run: bool = typer.Option(False, "--dry-run", help="Fetch but do not save"),  # noqa: B008
) -> None:
    """Fetch industry statistics (tradestat imports, AMFI AUM, PPAC consumption) and save them."""
    from stockintel.analytics.business_service import collect_industry_stats

    months = [(int(a[:4]), int(a[5:7])) for a in (amfi or [])]
    out = collect_industry_stats(tradestat_year=tradestat_year, industries=industry or None, amfi_months=months,
                                 ppac_years=ppac or [], save=not dry_run)
    console.print_json(json.dumps(out))
