"""``stockintel score ...`` - red flags, scores, tiers, shortlist."""

from __future__ import annotations

import json
from datetime import date

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="Red flags, pillar scores, tiers and the shortlist", no_args_is_help=True)
console = Console()


def _as_of(value: str | None) -> date:
    return date.fromisoformat(value) if value else date.today()


@app.command("flags")
def flags_cmd(
    isin: list[str] = typer.Option(None, "--isin", help="Company ISIN (repeat for more)"),
    pilot: bool = typer.Option(False, "--pilot", help="All pilot / tier-C / watchlist companies"),
    as_of: str = typer.Option(None, help="Date YYYY-MM-DD (default today)"),
    show_unknown: bool = typer.Option(False, help="Also print rules without data"),
) -> None:
    """Evaluate red-flag rules and open / refresh / close flags."""
    from stockintel.core.db import session_scope
    from stockintel.scoring import redflags
    from stockintel.scoring.service import companies_by_isin, deep_companies

    if not isin and not pilot:
        raise typer.BadParameter("give --isin or --pilot")
    d = _as_of(as_of)
    with session_scope() as s:
        companies = companies_by_isin(s, isin) if isin else deep_companies(s)
        if isin and len(companies) == 1:
            res = redflags.evaluate_company(s, companies[0], d)
            redflags.apply_results(s, companies[0], res)
            t = Table("rule", "status", "severity", "summary / note")
            for rid, r in res.items():
                if r.status == "unknown" and not show_unknown:
                    continue
                sev = r.severity or redflags.rule_specs().get(rid, {}).get("severity", "")
                t.add_row(rid, r.status, sev if r.is_flag else "", (r.evidence.get("summary") or r.note or "")[:100])
            console.print(t)
            return
        summary = redflags.run_flags(s, companies, d)
    console.print_json(json.dumps(summary, default=str))


@app.command("score")
def score_cmd(as_of: str = typer.Option(None, help="Date YYYY-MM-DD (default today)"),
              no_flags: bool = typer.Option(False, help="Skip the red-flag run")) -> None:
    """Red flags + pillar scores for the scoring set."""
    from stockintel.scoring.service import score_all

    console.print_json(json.dumps(score_all(_as_of(as_of), with_flags=not no_flags), default=str))


@app.command("tiers")
def tiers_cmd(as_of: str = typer.Option(None, help="Date YYYY-MM-DD (default today)")) -> None:
    """Recompute tiers A / B / C."""
    from stockintel.scoring.service import update_tiers

    res = update_tiers(_as_of(as_of))
    res.pop("tier_c_reasons", None)
    console.print_json(json.dumps(res, default=str))


@app.command("shortlist")
def shortlist_cmd(as_of: str = typer.Option(None, help="Date YYYY-MM-DD (default today)")) -> None:
    """Show the "worth investment" list."""
    from stockintel.scoring.service import shortlist

    rows = shortlist(_as_of(as_of))
    t = Table("#", "symbol", "name", "total", "coverage", "warnings")
    for r in rows:
        t.add_row(str(r["rank"]), r["symbol"] or "", r["name"][:40], f"{r['total']:.1f}",
                  f"{(r['coverage'] or 0):.0%}", str(r["warning_flags"]))
    console.print(t if rows else "[yellow]No company meets the shortlist rules.[/yellow]")
