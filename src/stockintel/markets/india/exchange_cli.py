"""CLI for exchange data: ``stockintel exchange ...`` (NSE + BSE).

Without ``--save`` the commands only fetch and print; with ``--save`` they write to the
database through ``exchange_service``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from stockintel.markets.india import exchange_service as svc
from stockintel.markets.india.announcement_rules import classify_announcement
from stockintel.markets.india.exchange_common import merge_by_isin

app = typer.Typer(help="NSE / BSE exchange data (companies, prices, announcements, filings)", no_args_is_help=True)
console = Console()


def _table(title: str, columns: Sequence[str], rows: Sequence[Sequence[Any]], limit: int) -> None:
    t = Table(title=f"{title} ({len(rows)} rows{', first ' + str(limit) if len(rows) > limit else ''})")
    for c in columns:
        t.add_column(c, overflow="fold")
    for r in rows[:limit]:
        t.add_row(*["" if v is None else str(v) for v in r])
    console.print(t)


def _date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


@app.command()
def companies(save: bool = typer.Option(False, help="Write to the database"),
              sme: bool = typer.Option(True, help="Include the NSE SME board"),
              limit: int = typer.Option(20)) -> None:
    """All listed company equities (NSE + BSE merged by ISIN)."""
    if save:
        console.print(svc.sync_companies(include_sme=sme))
        return
    with svc.NseAdapter() as nse:
        n = nse.list_companies(include_sme=sme)
    with svc.BseAdapter() as bse:
        b = bse.list_companies()
    merged = merge_by_isin(n, b)
    console.print(f"NSE {len(n)}, BSE {len(b)}, merged {len(merged)}")
    _table("Companies", ["ISIN", "Name", "Listings", "Face value"],
           [(c.isin, c.name, ", ".join(f"{x.exchange}:{x.symbol}/{x.series_or_group}" for x in c.listings),
             c.face_value) for c in merged], limit)


@app.command()
def industries(symbols: str = typer.Option("", help="Comma-separated NSE symbols (default: pilot universe)"),
               save: bool = typer.Option(False), limit: int = typer.Option(60)) -> None:
    """4-level industry classification (NSE quote API, BSE as fallback)."""
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()] or svc.pilot_symbols()
    if save:
        console.print(svc.sync_industries(syms))
        return
    infos, notes = svc.fetch_industries(syms)
    _table("Industries", ["Symbol", "ISIN", "Macro", "Sector", "Industry", "Basic industry", "Source"],
           [(i.symbol, i.isin, i.macro, i.sector, i.industry, i.basic_industry, i.source) for i in infos], limit)
    console.print(notes)


@app.command()
def prices(date_: str = typer.Option(None, "--date", help="Trade date YYYY-MM-DD (default: last weekday)"),
           exchange: str = typer.Option("all", help="nse | bse | all"),
           save: bool = typer.Option(False), limit: int = typer.Option(20)) -> None:
    """Daily bhavcopy prices."""
    d = _date(date_) or svc.last_trading_day()
    exchanges = ("NSE", "BSE") if exchange == "all" else (exchange.upper(),)
    if save:
        console.print(svc.sync_prices(d, exchanges))
        return
    bars = []
    if "NSE" in exchanges:
        with svc.NseAdapter() as nse:
            bars += nse.daily_prices(d)
    if "BSE" in exchanges:
        with svc.BseAdapter() as bse:
            bars += bse.daily_prices(d)
    _table(f"Prices {d}", ["Exch", "Symbol", "ISIN", "Open", "High", "Low", "Close", "Volume", "Delivery"],
           [(b.exchange, b.symbol, b.isin, b.open, b.high, b.low, b.close, b.volume, b.delivery_qty) for b in bars],
           limit)


@app.command()
def announcements(since: str = typer.Option(None, help="Start date YYYY-MM-DD (default: 1 day ago)"),
                  until: str = typer.Option(None, help="End date YYYY-MM-DD"),
                  symbol: str = typer.Option(None, help="NSE symbol (comma-separated list allowed)"),
                  exchange: str = typer.Option("all", help="nse | bse | all"),
                  save: bool = typer.Option(False), limit: int = typer.Option(30)) -> None:
    """Corporate announcements with rule-based classification."""
    start = datetime.combine(_date(since) or (date.today() - timedelta(days=1)), datetime.min.time())
    end = datetime.combine(_date(until), datetime.max.time()) if until else None
    syms = [s.strip().upper() for s in (symbol or "").split(",") if s.strip()] or None
    exchanges = ("NSE", "BSE") if exchange == "all" else (exchange.upper(),)
    if save:
        console.print(svc.sync_announcements(start, end, syms, exchanges))
        return
    recs = []
    if "NSE" in exchanges:
        with svc.NseAdapter() as nse:
            if syms and len(syms) == 1:
                recs += nse.announcements(start, end, symbol=syms[0])
            else:
                recs += [r for r in nse.announcements(start, end) if not syms or r.symbol in syms]
    if "BSE" in exchanges and not syms:
        with svc.BseAdapter() as bse:
            recs += bse.announcements(start, end)
    rows = []
    for r in sorted(recs, key=lambda x: x.announced_at, reverse=True):
        doc_type, conf, tags = classify_announcement(r)
        rows.append((r.announced_at.strftime("%Y-%m-%d %H:%M"), r.exchange, r.symbol, r.category,
                     (r.subject or "")[:90], f"{doc_type} {conf}", ",".join(tags)))
    _table("Announcements", ["Time", "Exch", "Symbol", "Category", "Subject", "Type", "Tags"], rows, limit)


@app.command()
def calendar(days: int = typer.Option(14, help="Days ahead"), limit: int = typer.Option(40)) -> None:
    """Upcoming board meetings and result dates (NSE + BSE)."""
    today = date.today()
    res = svc.sync_event_calendar(today, today + timedelta(days=days))
    recs = sorted(res.pop("records"), key=lambda r: r.event_date)
    _table("Event calendar", ["Date", "Exch", "Symbol", "Type", "Period end", "Purpose"],
           [(r.event_date, r.exchange, r.symbol, r.event_type, r.period_end, r.purpose) for r in recs], limit)
    console.print(res)


def _filing_rows(refs) -> list[tuple]:
    return [(f.doc_type, f.period_end, f.period_type, f.basis,
             f.published_at.strftime("%Y-%m-%d") if f.published_at else None, f.url) for f in refs]


def _isin_for(symbol: str) -> str:
    if len(symbol) == 12 and symbol.startswith("IN"):
        return symbol
    with svc.NseAdapter() as nse:
        isin = nse.isin_for(symbol)
    if not isin:
        raise typer.BadParameter(f"Unknown NSE symbol {symbol}")
    return isin


@app.command()
def filings(symbol: str = typer.Option(..., help="NSE symbol or ISIN"),
            from_: str = typer.Option(None, "--from", help="YYYY-MM-DD (default: 5 years ago)"),
            to: str = typer.Option(None, help="YYYY-MM-DD"), limit: int = typer.Option(60)) -> None:
    """Financial-result filings (XBRL and PDF links)."""
    refs = svc.list_result_filings(_isin_for(symbol), _date(from_), _date(to))
    _table(f"Result filings {symbol}", ["Type", "Period end", "Period", "Basis", "Published", "URL"],
           _filing_rows(refs), limit)


@app.command("annual-reports")
def annual_reports(symbol: str = typer.Option(..., help="NSE symbol or ISIN"), limit: int = typer.Option(30)) -> None:
    """Annual-report PDF links."""
    refs = svc.list_annual_reports(_isin_for(symbol))
    _table(f"Annual reports {symbol}", ["Type", "Period end", "Period", "Basis", "Published", "URL"],
           _filing_rows(refs), limit)


@app.command()
def shareholding(symbol: str = typer.Option(..., help="NSE symbol"), save: bool = typer.Option(False),
                 limit: int = typer.Option(40)) -> None:
    """Promoter / public shareholding per quarter (NSE)."""
    if save:
        console.print(svc.sync_shareholding([symbol]))
        return
    with svc.NseAdapter() as nse:
        recs = nse.shareholding(symbol, date(2000, 1, 1), date.today())
    _table(f"Shareholding {symbol}", ["Period end", "Category", "%"],
           [(r.period_end, r.category, r.pct) for r in recs], limit)


@app.command()
def ownership(save: bool = typer.Option(False), days: int = typer.Option(7, help="Insider-trade window"),
              limit: int = typer.Option(20)) -> None:
    """Pledges, insider trades and bulk/block deals (NSE)."""
    if save:
        console.print({"pledges": svc.sync_pledges(), "deals": svc.sync_market_deals(),
                       "insider": svc.sync_insider_trades(date.today() - timedelta(days=days), date.today())})
        return
    with svc.NseAdapter() as nse:
        deals = nse.market_deals()
        filings_ = nse.insider_trade_filings(date.today() - timedelta(days=days), date.today())
        pledges = nse.pledges()
    _table("Bulk/block deals", ["Date", "Type", "Symbol", "Client", "Side", "Qty", "Price"],
           [(d.deal_date, d.deal_type, d.symbol, d.client_name, d.side, d.quantity, d.price) for d in deals], limit)
    _table("Insider-trade filings (XBRL)", ["Published", "Symbol", "Regulation", "URL"],
           [(f.published_at, f.symbol, f.meta.get("regulation"), f.url) for f in filings_], limit)
    top = sorted(pledges, key=lambda p: p.pledged_pct_of_promoter or 0, reverse=True)
    _table("Pledges (highest share of promoter holding)", ["ISIN", "As of", "Promoter %", "Pledged % of promoter"],
           [(p.isin, p.as_of, p.promoter_holding_pct, p.pledged_pct_of_promoter) for p in top], limit)

