"""Exchange-data jobs (work package A) for the scheduler and the CLI.

Each ``sync_*`` function fetches with the NSE / BSE adapters, opens
``stockintel.core.db.session_scope()`` and saves through ``stockintel.core.repository``.
Every function returns a small dict of counts. All writes are upserts: safe to run again.

Source health: the adapters' HTTP clients get ``health_hook``, which records
``source_health`` in its own short session (HTTP 404 = "file not found" is not counted).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.contracts import AnnouncementRecord, FilingRef
from stockintel.core.db import session_scope
from stockintel.core.http import HttpClient, HttpError
from stockintel.core.logging import get_logger
from stockintel.core.universe import pilot_entries
from stockintel.markets.india.announcement_rules import classify_announcement
from stockintel.markets.india.bse import BseAdapter
from stockintel.markets.india.exchange_common import IndustryInfo, dedupe, merge_by_isin
from stockintel.markets.india.nse import NseAdapter

log = get_logger(__name__)

INDUSTRY_CACHE_HOURS = 24 * 30  # industry classification changes rarely


# --------------------------------------------------------------------------- health


def health_hook(source: str, ok: bool, error: str | None) -> None:
    """Record source health in a separate short transaction (never raises)."""
    if not ok and error and error.startswith("HTTP 404"):
        return  # a missing file (holiday bhavcopy) says nothing about the source
    try:
        with session_scope() as s:
            repo.record_source_health(s, source, ok, error)
    except Exception:  # health must never break a job
        log.debug("could not record health of %s", source, exc_info=True)


def _nse(**kw: Any) -> NseAdapter:
    return NseAdapter(health_hook=health_hook, **kw)


def _bse(**kw: Any) -> BseAdapter:
    return BseAdapter(health_hook=health_hook, **kw)


def _safe(label: str, fn: Callable[[], Any], default: Any) -> Any:
    try:
        return fn()
    except HttpError as exc:
        log.warning("%s failed: %s", label, exc)
        return default


# --------------------------------------------------------------------------- universe


def sync_companies(include_sme: bool = True) -> dict[str, int]:
    """Company master: NSE + BSE equity lists merged by ISIN."""
    with _nse() as nse:
        nse_list = _safe("NSE equity list", lambda: nse.list_companies(include_sme=include_sme), [])
    with _bse() as bse:
        bse_list = _safe("BSE scrip list", bse.list_companies, [])
    merged = merge_by_isin(nse_list, bse_list)
    if not merged:
        return {"nse": 0, "bse": 0, "companies": 0}
    with session_scope() as s:
        ids = repo.save_companies(s, merged)
    log.info("companies: NSE %d, BSE %d, merged %d", len(nse_list), len(bse_list), len(ids))
    return {"nse": len(nse_list), "bse": len(bse_list), "companies": len(ids)}


def _listings_by_isin(isins: Sequence[str] | None = None) -> dict[str, dict[str, str]]:
    """{isin: {"NSE": symbol, "BSE": scrip code}} from the database."""
    with session_scope() as s:
        stmt = select(m.Company.isin, m.Listing.exchange, m.Listing.symbol).join(
            m.Listing, m.Listing.company_id == m.Company.id)
        if isins is not None:
            stmt = stmt.where(m.Company.isin.in_(list(isins)))
        out: dict[str, dict[str, str]] = {}
        for isin, exch, sym in s.execute(stmt):
            out.setdefault(isin, {})[exch] = sym
    return out


def _nse_symbol_isin() -> dict[str, str]:
    return {lst["NSE"]: isin for isin, lst in _listings_by_isin().items() if "NSE" in lst}


def pilot_symbols() -> list[str]:
    return [e["symbol"] for e in pilot_entries()]


def update_industries(infos: Sequence[IndustryInfo]) -> int:
    """Write industry columns of ``company`` (direct UPDATE by ISIN)."""
    rows = [
        {"isin": i.isin, "macro": i.macro, "sector": i.sector, "industry": i.industry, "basic": i.basic_industry,
         "src": i.source}
        for i in infos if i.isin and not i.is_empty
    ]
    if not rows:
        return 0
    with session_scope() as s:
        s.execute(
            text(
                "UPDATE company SET industry_macro = :macro, industry_sector = :sector, industry = :industry, "
                "industry_basic = :basic, meta = meta || jsonb_build_object('industry_source', CAST(:src AS text)), "
                "updated_at = now() WHERE isin = :isin"
            ),
            rows,
        )
    return len(rows)


def fetch_industries(symbols: Sequence[str]) -> tuple[list[IndustryInfo], dict[str, Any]]:
    """4-level industry for NSE symbols: NSE quote API first, BSE ``ComHeadernew`` for the rest."""
    info: dict[str, IndustryInfo] = {}
    notes: dict[str, Any] = {}
    with _nse(cache_ttl_hours=INDUSTRY_CACHE_HOURS) as nse:
        info.update(_safe("NSE quote", lambda: nse.industry_classification(symbols), {}))
        notes["nse_quote_refused"] = nse.quote_refused
        missing = [s for s in symbols if s not in info]
        isin_by_symbol = _nse_symbol_isin()
        if any(s not in isin_by_symbol for s in missing):
            isin_by_symbol.update(_safe("NSE list", nse.isin_by_symbol, {}))
    if missing:
        with _bse(cache_ttl_hours=INDUSTRY_CACHE_HOURS) as bse:
            code_by_isin = {isin: lst["BSE"] for isin, lst in _listings_by_isin().items() if "BSE" in lst}
            if any(isin_by_symbol.get(s) not in code_by_isin for s in missing):
                code_by_isin.update(_safe("BSE list", bse.code_by_isin, {}))
            pairs = {s: code_by_isin.get(isin_by_symbol.get(s, "")) for s in missing}
            codes = [c for c in pairs.values() if c]
            by_code = bse.industry_classification(codes)
            for sym, code in pairs.items():
                rec = by_code.get(code or "")
                if rec:
                    rec.symbol = sym
                    rec.isin = rec.isin or isin_by_symbol.get(sym)
                    info[sym] = rec
            notes["no_bse_listing"] = sorted(s for s, c in pairs.items() if not c)
    notes["not_found"] = sorted(set(symbols) - set(info))
    return list(info.values()), notes


def sync_industries(symbols: Sequence[str] | None = None) -> dict[str, Any]:
    """Industry classification for NSE symbols (default: the pilot universe) -> company columns."""
    symbols = list(symbols or pilot_symbols())
    infos, notes = fetch_industries(symbols)
    updated = update_industries(infos)
    by_source: dict[str, int] = {}
    for i in infos:
        by_source[i.source] = by_source.get(i.source, 0) + 1
    return {"requested": len(symbols), "found": len(infos), "updated": updated, "by_source": by_source, **notes}


# --------------------------------------------------------------------------- prices


def last_trading_day(today: date | None = None) -> date:
    """Latest weekday before or on ``today`` (exchange holidays are not known here)."""
    d = today or datetime.now(UTC).astimezone().date()
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def sync_prices(trade_date: date, exchanges: Sequence[str] = ("NSE", "BSE")) -> dict[str, int]:
    out: dict[str, int] = {}
    if "NSE" in exchanges:
        with _nse() as nse:
            bars = _safe("NSE bhavcopy", lambda: nse.daily_prices(trade_date), [])
        with session_scope() as s:
            out["nse_bars"], out["nse_saved"] = len(bars), repo.save_prices(s, bars)
    if "BSE" in exchanges:
        with _bse() as bse:
            bars = _safe("BSE bhavcopy", lambda: bse.daily_prices(trade_date), [])
        with session_scope() as s:
            out["bse_bars"], out["bse_saved"] = len(bars), repo.save_prices(s, bars)
    return out


# --------------------------------------------------------------------------- announcements


def _save_announcements(records: Sequence[AnnouncementRecord]) -> int:
    """Save announcements and set ``classified_type``, ``classified_confidence`` and ``classified_tags``."""
    records = dedupe(list(records), key=lambda r: (r.exchange, r.exchange_ref))
    if not records:
        return 0
    types: list[dict[str, Any]] = []
    for rec in records:
        doc_type, conf, tags = classify_announcement(rec)
        rec.raw["_classification"] = {"type": doc_type, "confidence": conf, "tags": tags}
        types.append({"t": doc_type, "c": conf, "g": json.dumps(tags), "e": rec.exchange, "r": rec.exchange_ref})
    with session_scope() as s:
        n = repo.save_announcements(s, records)
        s.execute(text("UPDATE announcement SET classified_type = :t, classified_confidence = :c, "
                       "classified_tags = CAST(:g AS jsonb) WHERE exchange = :e AND exchange_ref = :r"), types)
    return n


def sync_announcements(since: datetime, until: datetime | None = None, symbols: Sequence[str] | None = None,
                       exchanges: Sequence[str] = ("NSE", "BSE")) -> dict[str, int]:
    """Announcements of NSE and BSE between ``since`` and ``until``.

    ``symbols`` (NSE symbols) limits the result; on BSE they are mapped to scrip codes by ISIN.
    """
    out: dict[str, int] = {}
    wanted = set(symbols) if symbols else None
    isin_by_symbol: dict[str, str] = _nse_symbol_isin() if wanted is not None else {}
    if "NSE" in exchanges:
        with _nse() as nse:
            if wanted is not None and len(wanted) == 1:
                recs = _safe("NSE announcements", lambda: nse.announcements(since, until, symbol=next(iter(wanted))), [])
            else:
                recs = _safe("NSE announcements", lambda: nse.announcements(since, until), [])
            if wanted is not None:
                recs = [r for r in recs if r.symbol in wanted]
                if not isin_by_symbol:
                    isin_by_symbol = _safe("NSE list", nse.isin_by_symbol, {})
        out["nse_fetched"], out["nse_saved"] = len(recs), _save_announcements(recs)
    if "BSE" in exchanges:
        with _bse() as bse:
            if wanted is None:
                recs = _safe("BSE announcements", lambda: bse.announcements(since, until), [])
            else:
                code_by_isin = {i: lst["BSE"] for i, lst in _listings_by_isin().items() if "BSE" in lst} \
                    or _safe("BSE list", bse.code_by_isin, {})
                codes = sorted({code_by_isin[isin_by_symbol[s]] for s in wanted
                                if s in isin_by_symbol and isin_by_symbol[s] in code_by_isin})
                days = max(1, ((until or datetime.now(UTC)) - since).days + 1)
                if len(codes) > 12 * days:  # the full feed is cheaper (about 11 pages per day)
                    recs = [r for r in _safe("BSE announcements", lambda: bse.announcements(since, until), [])
                            if r.symbol in set(codes)]
                else:
                    recs = []
                    for code in codes:
                        recs += _safe(f"BSE announcements {code}",
                                      lambda c=code: bse.announcements(since, until, symbol=c), [])
        out["bse_fetched"], out["bse_saved"] = len(recs), _save_announcements(recs)
    return out


# --------------------------------------------------------------------------- calendar


def sync_event_calendar(from_date: date, to_date: date) -> dict[str, Any]:
    """Board meetings / result dates from NSE (event calendar) and BSE (forthcoming results).

    TODO(shared): there is no repository function or table for calendar rows yet; they are
    returned (``records``) for the calendar engine, and counted here.
    """
    with _nse() as nse:
        nse_recs = _safe("NSE event calendar", lambda: nse.event_calendar(from_date, to_date), [])
    with _bse() as bse:
        bse_recs = _safe("BSE forthcoming results", lambda: bse.event_calendar(from_date, to_date), [])
    records = nse_recs + bse_recs
    by_type: dict[str, int] = {}
    for r in records:
        by_type[r.event_type] = by_type.get(r.event_type, 0) + 1
    return {"nse": len(nse_recs), "bse": len(bse_recs), "by_type": by_type, "records": records}


# --------------------------------------------------------------------------- filings (links only)


def _symbols_for(isin: str) -> dict[str, str]:
    found = _listings_by_isin([isin]).get(isin, {})
    if "NSE" not in found:
        with _nse() as nse:
            sym = next((s for s, i in _safe("NSE list", nse.isin_by_symbol, {}).items() if i == isin), None)
            if sym:
                found["NSE"] = sym
    if "BSE" not in found:
        with _bse() as bse:
            code = _safe("BSE list", bse.code_by_isin, {}).get(isin)
            if code:
                found["BSE"] = code
    return found


def list_result_filings(isin: str, from_date: date | None = None, to_date: date | None = None) -> list[FilingRef]:
    """Result filings (XBRL + PDF links) of one company. NSE first; BSE PDFs when NSE gives nothing."""
    to_date = to_date or date.today()
    from_date = from_date or to_date.replace(year=to_date.year - 5)
    syms = _symbols_for(isin)
    refs: list[FilingRef] = []
    if "NSE" in syms:
        with _nse() as nse:
            refs = _safe("NSE result filings", lambda: nse.financial_result_filings(syms["NSE"], from_date, to_date), [])
    if not refs and "BSE" in syms:
        with _bse() as bse:
            refs = _safe("BSE result filings", lambda: bse.financial_result_filings(syms["BSE"], from_date, to_date), [])
    for r in refs:
        r.isin = r.isin or isin
    return refs


def list_annual_reports(isin: str) -> list[FilingRef]:
    """Annual-report PDF links of one company (NSE, else BSE)."""
    syms = _symbols_for(isin)
    refs: list[FilingRef] = []
    if "NSE" in syms:
        with _nse() as nse:
            refs = _safe("NSE annual reports", lambda: nse.annual_reports(syms["NSE"]), [])
    if not refs and "BSE" in syms:
        with _bse() as bse:
            refs = _safe("BSE annual reports", lambda: bse.annual_reports(syms["BSE"]), [])
    for r in refs:
        r.isin = r.isin or isin
    return refs


def alternate_annual_report(ref: FilingRef, isin: str) -> FilingRef | None:
    """The same annual report (same fiscal year end) at the other exchange, or None."""
    syms = _symbols_for(isin)
    refs: list[FilingRef] = []
    if ref.source == "nse" and "BSE" in syms:
        with _bse() as bse:
            refs = _safe("BSE annual reports", lambda: bse.annual_reports(syms["BSE"]), [])
    elif ref.source == "bse" and "NSE" in syms:
        with _nse() as nse:
            refs = _safe("NSE annual reports", lambda: nse.annual_reports(syms["NSE"]), [])
    for r in refs:
        if r.period_end is not None and r.period_end == ref.period_end:
            r.isin = r.isin or isin
            return r
    return None


def list_shareholding_filings(isin: str) -> list[FilingRef]:
    syms = _symbols_for(isin)
    if "NSE" not in syms:
        return []
    with _nse() as nse:
        return _safe("NSE shareholding", lambda: nse.shareholding_filings(syms["NSE"]), [])


# --------------------------------------------------------------------------- ownership data


def sync_shareholding(symbols: Sequence[str] | None = None, years: int = 5) -> dict[str, int]:
    """Promoter / public summary per quarter for NSE symbols (default: pilot)."""
    symbols = list(symbols or pilot_symbols())
    to_date = date.today()
    from_date = to_date.replace(year=to_date.year - years)
    recs = []
    with _nse() as nse:
        for sym in symbols:
            recs += _safe(f"NSE shareholding {sym}", lambda s=sym: nse.shareholding(s, from_date, to_date), [])
    recs = dedupe(recs, key=lambda r: (r.isin, r.period_end, r.category))
    with session_scope() as s:
        saved = repo.save_shareholding(s, recs)
    return {"symbols": len(symbols), "records": len(recs), "saved": saved}


def sync_pledges() -> dict[str, int]:
    """Promoter encumbrance snapshot of all NSE companies."""
    with _nse() as nse:
        recs = _safe("NSE pledges", nse.pledges, [])
    with session_scope() as s:
        saved = repo.save_pledges(s, recs)
    return {"records": len(recs), "saved": saved}


def sync_insider_trades(from_date: date, to_date: date) -> dict[str, int]:
    """SEBI PIT trades with details (NSE legacy feed). Current filings are XBRL links only:
    see ``NseAdapter.insider_trade_filings``."""
    with _nse() as nse:
        recs = _safe("NSE PIT", lambda: nse.insider_trades(from_date, to_date), [])
    with session_scope() as s:
        saved = repo.save_insider_trades(s, recs)
    return {"records": len(recs), "saved": saved}


def sync_market_deals() -> dict[str, int]:
    """Bulk and block deals of the latest trading day (NSE)."""
    with _nse() as nse:
        recs = _safe("NSE deals", nse.market_deals, [])
    with session_scope() as s:
        saved = repo.save_market_deals(s, [r for r in recs if r.isin])
    return {"records": len(recs), "saved": saved}


def http_client(source: str) -> HttpClient:
    """An HTTP client with the health hook (for ad-hoc use)."""
    return HttpClient(source, health_hook=health_hook)
