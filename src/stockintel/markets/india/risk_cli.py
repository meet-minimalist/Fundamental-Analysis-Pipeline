"""``stockintel risk ...`` - risk and reputation data (SEBI, exchanges, AMFI, CRAs, IBBI, news, MCA)."""
# ruff: noqa: B008  (typer options in defaults are the normal typer style)

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from stockintel.markets.india import risk_service as svc

app = typer.Typer(help="Risk and reputation data: SEBI orders, exchange fines, surveillance, AMFI, ratings, "
                       "IBBI, news", no_args_is_help=True)
console = Console()

DRY = typer.Option(False, "--dry-run", help="Fetch and match, print a table, write nothing")
ISINS = typer.Option(None, "--isin", help="Limit to these ISINs (repeat). Default: pilot companies")


def _show(res: svc.SyncResult, dry_run: bool, max_rows: int = 40) -> None:
    console.print(f"[bold]{res.name}[/bold]: fetched {res.fetched}, matched {res.matched}, saved {res.saved}"
                  + (" (dry run)" if dry_run else ""))
    if res.sources:
        st = Table(title="Sources")
        st.add_column("source")
        st.add_column("status")
        for k, v in res.sources.items():
            st.add_row(k, v)
        console.print(st)
    if res.rows:
        t = Table(title=f"{res.name} (first {min(max_rows, len(res.rows))} of {len(res.rows)})")
        cols = list(res.rows[0].keys())
        for c in cols:
            t.add_column(c)
        for row in res.rows[:max_rows]:
            t.add_row(*["" if row.get(c) is None else str(row.get(c)) for c in cols])
        console.print(t)
    for e in res.errors[:10]:
        console.print(f"[red]{e}[/red]")


@app.command("sebi")
def sebi(days: int = typer.Option(7, help="Orders of the last N days"), dry_run: bool = DRY) -> None:
    """SEBI enforcement orders (adjudication, settlement, chairperson/members, ED/CGM, recovery)."""
    _show(svc.sync_sebi_orders(date.today() - timedelta(days=days), dry_run=dry_run), dry_run)


@app.command("fines")
def fines(dry_run: bool = DRY) -> None:
    """NSE SOP fines and promoter-freeze / Z-category list."""
    _show(svc.sync_exchange_fines(dry_run=dry_run), dry_run)


@app.command("surveillance")
def surveillance(dry_run: bool = DRY) -> None:
    """NSE ASM / GSM / ESM / IBC / T2T lists."""
    _show(svc.sync_surveillance(dry_run=dry_run), dry_run)


@app.command("amfi")
def amfi(dry_run: bool = DRY) -> None:
    """AMFI large / mid / small cap list -> company.size_category."""
    _show(svc.sync_amfi_categories(dry_run=dry_run), dry_run)


@app.command("ratings")
def ratings(isin: list[str] = ISINS,
            agency: list[str] = typer.Option(None, help="crisil | icra | care | indiaratings (repeat)"),
            dry_run: bool = DRY) -> None:
    """Credit-rating actions from CRISIL, ICRA, CARE and India Ratings."""
    _show(svc.sync_ratings(isin or None, agencies=agency or None, dry_run=dry_run), dry_run)


@app.command("ibbi")
def ibbi(days: int = typer.Option(14, help="Announcements of the last N days"), isin: list[str] = ISINS,
         search: bool = typer.Option(True, help="Also search each company name"), dry_run: bool = DRY) -> None:
    """IBBI public announcements (CIRP, liquidation)."""
    _show(svc.sync_ibbi(date.today() - timedelta(days=days), isin or None, search_companies=search,
                        dry_run=dry_run), dry_run)


@app.command("news")
def news(isin: list[str] = ISINS, days: int = typer.Option(7, help="Last N days"),
         feeds: bool = typer.Option(True, help="Also read business-news RSS feeds"), dry_run: bool = DRY) -> None:
    """Company news (Bing News RSS per company + business RSS feeds; Google News RSS is robots-disallowed)."""
    _show(svc.sync_news(isin or None, days, business_feeds=feeds, dry_run=dry_run), dry_run)


@app.command("mca-import")
def mca_import(company_csv: Path = typer.Option(None, help="Manual MCA company CSV"),
               director_csv: Path = typer.Option(None, help="Manual MCA director CSV")) -> None:
    """Read manual MCA CSV files (MCA21 master data needs a captcha, so there is no automatic fetch)."""
    from stockintel.markets.india import mca

    console.print(mca.CAPTCHA_GAP)
    if company_csv:
        console.print(f"{len(mca.read_company_csv(company_csv))} company rows read")
    if director_csv:
        console.print(f"{len(mca.read_director_csv(director_csv))} director rows read")
