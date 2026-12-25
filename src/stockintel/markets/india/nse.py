"""NSE adapter (National Stock Exchange of India): company list, prices, filings.

Sources (all public, no login):

* Archive files on ``archives_url`` (nsearchives.nseindia.com): equity lists, UDiFF bhavcopy,
  security-wise delivery file, bulk / block deal files of the latest trading day.
* JSON APIs on www.nseindia.com/api/... They need session cookies from a first visit to a
  public page (``warmup``) and browser-like Accept / Referer headers.
  The quote API (``/api/quote-equity``) answers HTTP 403 to this client; the adapter stops
  calling it at the first 401/403 and the service uses BSE for the industry classification.

The adapter only fetches and parses. It returns contract records and never writes to the database.
Parsing functions are module-level and pure, so tests run on saved samples.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from stockintel.core.contracts import (
    AnnouncementRecord,
    Basis,
    CompanyRecord,
    DocType,
    EventCalendarRecord,
    EventType,
    FilingRef,
    InsiderTradeRecord,
    MarketDealRecord,
    PeriodType,
    PledgeRecord,
    PriceBar,
    ShareholdingRecord,
)
from stockintel.core.http import HealthHook, HttpClient, HttpError, RobotsDisallowed
from stockintel.core.logging import get_logger
from stockintel.markets.india.announcement_rules import classify_announcement
from stockintel.markets.india.exchange_common import (
    IST,
    IndustryInfo,
    clean_label,
    dedupe,
    fiscal_year_end_from_years,
    in_window,
    is_company_isin,
    is_quarter_end,
    ist_date_range,
    listing,
    normalize_company_name,
    parse_date,
    parse_datetime,
    parse_udiff_bhavcopy,
    period_end_from_text,
    period_type_from_range,
    stable_ref,
    to_decimal,
    to_float,
    to_int,
)

log = get_logger(__name__)

SOURCE = "nse"
EXCHANGE = "NSE"
API_HEADERS = {"Accept": "application/json, text/plain, */*", "Referer": "https://www.nseindia.com/"}
HTML_HEADERS = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
FILINGS_REFERER = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"
REFUSED = (401, 403)
_EPOCH = datetime(1970, 1, 1, tzinfo=IST)


def _nse_date(d: date) -> str:
    return d.strftime("%d-%m-%Y")


def _norm_header(name: str | None) -> str:
    return (name or "").strip().upper().replace("_", " ")


def _csv_rows(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    return [
        {_norm_header(k): (v or "").strip() for k, v in row.items() if k is not None}
        for row in reader
    ]


def _url(value: Any, archives_url: str) -> str | None:
    text = str(value or "").strip()
    if not text or text in ("-", "null") or text.endswith(("/null", "/-", "/")):
        return None  # NSE sends "-" (or a folder with "-" as file name) when there is no file
    if text.startswith(("http://", "https://")):
        return text
    return archives_url.rstrip("/") + "/" + text.lstrip("/")


def _rows(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        inner = data.get("data")
        if isinstance(inner, list):
            return [r for r in inner if isinstance(r, dict)]
    return []


# --------------------------------------------------------------------------- parsers: universe


def parse_equity_list(text: str, *, sme: bool = False) -> list[CompanyRecord]:
    """``EQUITY_L.csv`` / ``SME_EQUITY_L.csv`` -> CompanyRecord with one NSE listing."""
    out: list[CompanyRecord] = []
    for row in _csv_rows(text):
        isin = row.get("ISIN NUMBER", "").upper()
        symbol = row.get("SYMBOL", "")
        if not symbol or not is_company_isin(isin):
            continue
        meta: dict[str, Any] = {"nse_sme": True} if sme else {}
        out.append(
            CompanyRecord(
                isin=isin,
                name=row.get("NAME OF COMPANY") or symbol,
                face_value=to_decimal(row.get("FACE VALUE")),
                listings=[listing(EXCHANGE, symbol, row.get("SERIES"), parse_date(row.get("DATE OF LISTING")))],
                meta=meta,
            )
        )
    return dedupe(out, key=lambda r: r.isin)


def parse_quote_industry(data: dict[str, Any], symbol: str) -> IndustryInfo | None:
    """``/api/quote-equity`` -> 4-level industry (``industryInfo``: macro, sector, industry, basicIndustry)."""
    info = data.get("industryInfo") or {}
    meta = data.get("info") or data.get("metadata") or {}
    rec = IndustryInfo(
        isin=(meta.get("isin") or None),
        symbol=symbol,
        macro=clean_label(info.get("macro")),
        sector=clean_label(info.get("sector")),
        industry=clean_label(info.get("industry")),
        basic_industry=clean_label(info.get("basicIndustry")),
        source=SOURCE,
    )
    return None if rec.is_empty else rec


# --------------------------------------------------------------------------- parsers: announcements, calendar


def parse_announcements(data: Any, archives_url: str = "https://nsearchives.nseindia.com") -> list[AnnouncementRecord]:
    """``/api/corporate-announcements`` -> AnnouncementRecord (``exchange_ref`` = NSE ``seq_id``)."""
    out: list[AnnouncementRecord] = []
    for row in _rows(data):
        announced = parse_datetime(row.get("an_dt")) or parse_datetime(row.get("sort_date")) \
            or parse_datetime(row.get("exchdisstime"))
        if announced is None:
            continue
        url = _url(row.get("attchmntFile"), archives_url) or _url(row.get("attFilePath"), archives_url)
        ref = str(row.get("seq_id") or "").strip() or stable_ref(row.get("symbol"), row.get("dt"), url)
        isin = (row.get("sm_isin") or "").strip().upper() or None
        raw = {k: v for k, v in row.items() if k != "voiceSummary"}  # NSE machine summary: not source text
        out.append(
            AnnouncementRecord(
                exchange=EXCHANGE,
                exchange_ref=ref,
                symbol=(row.get("symbol") or None),
                isin=isin if is_company_isin(isin) else None,
                company_name=row.get("sm_name"),
                category=clean_label(row.get("desc")),
                subcategory=None,
                subject=clean_label(row.get("attchmntText")),
                announced_at=announced,
                attachment_url=url,
                raw=raw,
            )
        )
    return dedupe(out, key=lambda r: r.exchange_ref)


def event_type_from_purpose(purpose: str | None, description: str | None = None) -> str:
    text = f"{purpose or ''} {description or ''}".lower()
    if "financial result" in text or "financial statement" in text or "results" in (purpose or "").lower():
        return EventType.RESULTS.value
    if "annual general meeting" in text or "agm" in (purpose or "").lower().split():
        return EventType.AGM.value
    return EventType.BOARD_MEETING.value


def parse_event_calendar(data: Any, isin_by_symbol: dict[str, str] | None = None) -> list[EventCalendarRecord]:
    """``/api/event-calendar`` -> EventCalendarRecord (period_end from the description when named)."""
    isin_by_symbol = isin_by_symbol or {}
    out: list[EventCalendarRecord] = []
    for row in _rows(data):
        when = parse_date(row.get("date"))
        if when is None:
            continue
        purpose = clean_label(row.get("purpose"))
        desc = clean_label(row.get("bm_desc"))
        event_type = event_type_from_purpose(purpose, desc)
        symbol = (row.get("symbol") or "").strip() or None
        out.append(
            EventCalendarRecord(
                exchange=EXCHANGE,
                symbol=symbol,
                isin=isin_by_symbol.get(symbol or ""),
                event_type=event_type,
                event_date=when,
                purpose=purpose,
                period_end=period_end_from_text(desc) if event_type == EventType.RESULTS.value else None,
                raw=row,
            )
        )
    return out


# --------------------------------------------------------------------------- parsers: filings


def _basis(value: Any) -> str | None:
    text = str(value or "").lower()
    if "non-consolidated" in text or "standalone" in text or "non consolidated" in text:
        return Basis.STANDALONE.value
    if "consolidated" in text:
        return Basis.CONSOLIDATED.value
    return None


def parse_integrated_results(data: Any, archives_url: str = "https://nsearchives.nseindia.com") -> list[FilingRef]:
    """``/api/integrated-filing-results`` (Integrated Filing - Financials, Feb 2025 on) -> FilingRef.

    Each row gives an XBRL file (doc_type ``results_xbrl``) and sometimes a PDF (``results``).
    """
    out: list[FilingRef] = []
    for row in _rows(data):
        period_end = parse_date(row.get("qe_Date"))
        published = parse_datetime(row.get("broadcast_Date")) or parse_datetime(row.get("creation_Date"))
        basis = _basis(row.get("consolidated"))
        meta = {
            "format": "integrated",
            "audited": row.get("audited"),
            "submission": row.get("type_Sub"),
            "seq_id": row.get("seq_Id"),
            "ixbrl_url": _url(row.get("ixbrl"), archives_url),
            "revised_at": row.get("revised_Date"),
            "bank": row.get("bank"),
        }
        title = f"{row.get('type') or 'Integrated Filing- Financials'} {row.get('consolidated') or ''} " \
                f"{row.get('qe_Date') or ''} ({row.get('type_Sub') or 'Original'})".replace("  ", " ")
        common = dict(source=SOURCE, symbol=row.get("symbol"), title=title, published_at=published,
                      period_end=period_end, period_type=PeriodType.QUARTER.value, basis=basis)
        xbrl = _url(row.get("xbrl"), archives_url)
        if xbrl:
            out.append(FilingRef(url=xbrl, doc_type=DocType.RESULTS_XBRL.value, meta=dict(meta), **common))
        pdf = _url(row.get("pdf_attach"), archives_url)
        if pdf and pdf.lower().endswith(".pdf"):
            out.append(FilingRef(url=pdf, doc_type=DocType.RESULTS.value, meta=dict(meta), **common))
    return dedupe(out, key=lambda f: f.url)


def parse_legacy_results(data: Any, archives_url: str = "https://nsearchives.nseindia.com") -> list[FilingRef]:
    """``/api/corporates-financial-results`` (old format, up to Jan 2025) -> FilingRef (XBRL)."""
    out: list[FilingRef] = []
    for row in _rows(data):
        xbrl = _url(row.get("xbrl"), archives_url)
        if not xbrl:
            continue
        start, end = parse_date(row.get("fromDate")), parse_date(row.get("toDate"))
        isin = (row.get("isin") or "").upper() or None
        out.append(
            FilingRef(
                url=xbrl,
                doc_type=DocType.RESULTS_XBRL.value,
                source=SOURCE,
                isin=isin if is_company_isin(isin) else None,
                symbol=row.get("symbol"),
                title=f"Financial results {row.get('relatingTo') or ''} {row.get('consolidated') or ''} "
                      f"{row.get('toDate') or ''}".strip(),
                published_at=parse_datetime(row.get("broadCastDate")) or parse_datetime(row.get("filingDate")),
                period_end=end,
                period_type=period_type_from_range(start, end) or (row.get("period") or None),
                basis=_basis(row.get("consolidated")),
                meta={
                    "format": "legacy",
                    "audited": row.get("audited"),
                    "cumulative": row.get("cumulative"),
                    "relating_to": row.get("relatingTo"),
                    "period_start": start.isoformat() if start else None,
                    "seq_id": row.get("seqNumber"),
                    "bank": row.get("bank"),
                    "ind_as": row.get("indAs"),
                },
            )
        )
    return dedupe(out, key=lambda f: f.url)


def result_pdf_filings(announcements: Iterable[AnnouncementRecord], source: str = SOURCE) -> list[FilingRef]:
    """Financial-result PDFs from announcements (classified as ``results``)."""
    out: list[FilingRef] = []
    for ann in announcements:
        if not ann.attachment_url:
            continue
        doc_type, confidence, tags = classify_announcement(ann)
        if doc_type != DocType.RESULTS.value:
            continue
        text = " ".join(t for t in (ann.subject, ann.body) if t)
        period_end = period_end_from_text(text)
        out.append(
            FilingRef(
                url=ann.attachment_url,
                doc_type=DocType.RESULTS.value,
                source=source,
                isin=ann.isin,
                symbol=ann.symbol,
                title=" - ".join(t for t in (ann.category, (ann.subject or "")[:200]) if t),
                published_at=ann.announced_at,
                period_end=period_end,
                period_type=None,
                basis=None,
                meta={"exchange_ref": ann.exchange_ref, "confidence": confidence, "tags": tags},
            )
        )
    return dedupe(out, key=lambda f: f.url)


def parse_annual_reports(data: Any, symbol: str | None = None, isin: str | None = None,
                         archives_url: str = "https://nsearchives.nseindia.com") -> list[FilingRef]:
    """``/api/annual-reports`` -> FilingRef (doc_type ``annual_report``; fiscal year -> period_end)."""
    out: list[FilingRef] = []
    for row in _rows(data):
        url = _url(row.get("fileName"), archives_url)
        if not url:
            continue
        out.append(
            FilingRef(
                url=url,
                doc_type=DocType.ANNUAL_REPORT.value,
                source=SOURCE,
                isin=isin,
                symbol=symbol,
                title=f"Annual Report {row.get('fromYr')}-{row.get('toYr')} - {row.get('companyName') or ''}".strip(" -"),
                published_at=parse_datetime(row.get("broadcast_dttm"))
                or parse_datetime(row.get("disseminationDateTime")),
                period_end=fiscal_year_end_from_years(row.get("fromYr"), row.get("toYr")),
                period_type=PeriodType.YEAR.value,
                meta={"submission_type": row.get("submission_type"), "file_size": row.get("attFileSize")},
            )
        )
    return dedupe(out, key=lambda f: f.url)


def _shp_rows_latest(data: Any) -> list[dict[str, Any]]:
    """Shareholding rows, newest broadcast first, one row per period date."""
    rows = _rows(data)
    rows.sort(key=lambda r: parse_datetime(r.get("broadcastDate")) or _EPOCH, reverse=True)
    return dedupe(rows, key=lambda r: parse_date(r.get("date")))


def parse_shareholding(data: Any, isin: str | None = None, *, quarter_ends_only: bool = True,
                       archives_url: str = "https://nsearchives.nseindia.com") -> list[ShareholdingRecord]:
    """``/api/corporate-share-holdings-master`` -> category summary (promoter / public / other)."""
    out: list[ShareholdingRecord] = []
    for row in _shp_rows_latest(data):
        period_end = parse_date(row.get("date"))
        row_isin = (row.get("isin") or isin or "").upper()
        if period_end is None or not is_company_isin(row_isin):
            continue
        if quarter_ends_only and not is_quarter_end(period_end):
            continue
        src = _url(row.get("xbrl"), archives_url)
        values = {
            "promoter": to_float(row.get("pr_and_prgrp")),
            "public": to_float(row.get("public_val")),
            "other": to_float(row.get("employeeTrusts")),  # shares held by employee trusts
        }
        for category, pct in values.items():
            if pct is None or (category == "other" and pct == 0):
                continue
            out.append(ShareholdingRecord(isin=row_isin, period_end=period_end, category=category, pct=pct,
                                          source_url=src))
    return out


def parse_shareholding_filings(data: Any, isin: str | None = None,
                               archives_url: str = "https://nsearchives.nseindia.com") -> list[FilingRef]:
    """Shareholding-pattern XBRL files (doc_type ``shareholding_xbrl``)."""
    out: list[FilingRef] = []
    for row in _rows(data):
        url = _url(row.get("xbrl"), archives_url)
        if not url:
            continue
        period_end = parse_date(row.get("date"))
        row_isin = (row.get("isin") or isin or "").upper() or None
        out.append(
            FilingRef(
                url=url,
                doc_type=DocType.SHAREHOLDING_XBRL.value,
                source=SOURCE,
                isin=row_isin if is_company_isin(row_isin) else None,
                symbol=row.get("symbol"),
                title=f"Shareholding pattern {row.get('date') or ''}".strip(),
                published_at=parse_datetime(row.get("broadcastDate")),
                period_end=period_end,
                period_type=PeriodType.QUARTER.value if is_quarter_end(period_end) else PeriodType.INSTANT.value,
                meta={"record_id": row.get("recordId"), "revised": row.get("revisedData"),
                      "submission": row.get("desc")},
            )
        )
    return dedupe(out, key=lambda f: f.url)


# --------------------------------------------------------------------------- parsers: ownership events


def _txn_type(value: Any) -> str:
    text = str(value or "").lower()
    if "revok" in text or "release" in text:
        return "revoke"
    if "pledge" in text or "invocation" in text or "encumb" in text:
        return "pledge"
    if "buy" in text or "acqui" in text or "purchase" in text:
        return "buy"
    if "sell" in text or "sale" in text or "dispos" in text:
        return "sell"
    return "other"


def parse_insider_trades(data: Any, isin_by_symbol: dict[str, str]) -> list[InsiderTradeRecord]:
    """``/api/corporates-pit`` (SEBI PIT disclosures with trade details) -> InsiderTradeRecord.

    Rows whose symbol has no known ISIN are skipped (the contract needs an ISIN).
    """
    out: list[InsiderTradeRecord] = []
    for row in _rows(data):
        isin = isin_by_symbol.get((row.get("symbol") or "").strip())
        if not isin:
            continue
        out.append(
            InsiderTradeRecord(
                isin=isin,
                person_name=clean_label(row.get("acqName")),
                person_category=clean_label(row.get("personCategory")),
                txn_type=_txn_type(row.get("tdpTransactionType") or row.get("acqMode")),
                security_type=clean_label(row.get("secType")),
                shares=to_int(row.get("secAcq")),
                value=to_decimal(row.get("secVal")),
                txn_date_from=parse_date(row.get("acqfromDt")),
                txn_date_to=parse_date(row.get("acqtoDt")),
                disclosed_on=parse_date(row.get("intimDt")) or parse_date(row.get("date")),
                mode=clean_label(row.get("acqMode")),
                exchange=(row.get("exchange") or EXCHANGE),
                source_ref=stable_ref("NSE", "PIT", row.get("did"), row.get("pid"), row.get("acqName"),
                                      row.get("acqfromDt"), row.get("secAcq")),
            )
        )
    return dedupe(out, key=lambda r: r.source_ref)


def parse_insider_filings(data: Any, isin_by_symbol: dict[str, str] | None = None,
                          archives_url: str = "https://nsearchives.nseindia.com") -> list[FilingRef]:
    """``/api/corporates-pit-gg`` (current PIT feed: filing list, trade details only in XBRL) -> FilingRef."""
    isin_by_symbol = isin_by_symbol or {}
    out: list[FilingRef] = []
    for row in _rows(data):
        url = _url(row.get("xmlFileName"), archives_url) or _url(row.get("ixbrl"), archives_url)
        if not url:
            continue
        symbol = (row.get("symbol") or "").strip() or None
        out.append(
            FilingRef(
                url=url,
                doc_type=DocType.OTHER.value,
                source=SOURCE,
                isin=isin_by_symbol.get(symbol or ""),
                symbol=symbol,
                title=f"Insider trading disclosure - {row.get('regulation') or ''}".strip(" -"),
                published_at=parse_datetime(row.get("broadcastDateTime")),
                meta={"kind": "insider_trading_xbrl", "regulation": row.get("regulation"),
                      "submission": row.get("typeOfSubmission"), "app_id": row.get("appId"),
                      "ixbrl_url": _url(row.get("ixbrl"), archives_url)},
            )
        )
    return dedupe(out, key=lambda f: f.url)


def parse_pledges(data: Any, isin_by_name: dict[str, str], isin: str | None = None) -> list[PledgeRecord]:
    """``/api/corporate-pledgedata`` -> PledgeRecord (as_of = shareholding date of the row).

    Rows carry the company name only; ``isin_by_name`` maps ``normalize_company_name(name)`` to ISIN.
    """
    out: list[PledgeRecord] = []
    for row in _rows(data):
        row_isin = isin or isin_by_name.get(normalize_company_name(row.get("comName")))
        as_of = parse_date(row.get("shp")) or parse_date(row.get("broadcastDt"))
        if not row_isin or as_of is None:
            continue
        out.append(
            PledgeRecord(
                isin=row_isin,
                as_of=as_of,
                promoter_holding_pct=to_float(row.get("percPromoterHolding")),
                pledged_pct_of_promoter=to_float(row.get("percPromoterShares")),
                pledged_pct_of_total=to_float(row.get("percTotShares")),
                source=SOURCE,
            )
        )
    return dedupe(out, key=lambda r: (r.isin, r.as_of))


def parse_deals_csv(text: str, deal_type: str, isin_by_symbol: dict[str, str] | None = None) -> list[MarketDealRecord]:
    """``bulk.csv`` / ``block.csv`` (latest trading day) -> MarketDealRecord."""
    isin_by_symbol = isin_by_symbol or {}
    out: list[MarketDealRecord] = []
    for row in _csv_rows(text):
        deal_date = parse_date(row.get("DATE"))
        symbol = row.get("SYMBOL", "")
        if deal_date is None or not symbol:
            continue
        qty = to_int(row.get("QUANTITY TRADED"))
        price = to_float(row.get("TRADE PRICE / WGHT. AVG. PRICE"))
        side = (row.get("BUY/SELL") or "").lower() or None
        client = row.get("CLIENT NAME") or None
        out.append(
            MarketDealRecord(
                isin=isin_by_symbol.get(symbol),
                symbol=symbol,
                deal_date=deal_date,
                exchange=EXCHANGE,
                deal_type=deal_type,
                client_name=client,
                side=side,
                quantity=qty,
                price=price,
                source_ref=stable_ref("NSE", deal_type, deal_date.isoformat(), symbol, client, side, qty, price),
            )
        )
    return dedupe(out, key=lambda r: r.source_ref)


def parse_delivery(text: str) -> dict[tuple[str, str], int]:
    """``sec_bhavdata_full_DDMMYYYY.csv`` -> {(symbol, series): delivered quantity}."""
    out: dict[tuple[str, str], int] = {}
    for row in _csv_rows(text):
        qty = to_int(row.get("DELIV QTY"))
        if qty is not None:
            out[(row.get("SYMBOL", ""), row.get("SERIES", ""))] = qty
    return out


# --------------------------------------------------------------------------- adapter


class NseAdapter:
    """National Stock Exchange of India. Implements ``ExchangeAdapter`` (except surveillance).

    Use as a context manager, or call ``close()``. Pass ``http`` to share or mock a client.
    """

    name = SOURCE
    exchange = EXCHANGE

    def __init__(self, http: HttpClient | None = None, *, health_hook: HealthHook | None = None,
                 cache_ttl_hours: float | None = None):
        self.http = http or HttpClient(SOURCE, health_hook=health_hook, cache_ttl_hours=cache_ttl_hours)
        self._own_http = http is None
        self.archives_url = str(self.http.cfg.get("archives_url") or "https://nsearchives.nseindia.com").rstrip("/")
        self._warm = False
        self._companies: list[CompanyRecord] | None = None
        self.quote_refused: str | None = None  # reason, after the quote API refused once

    # ------------------------------------------------------------------ plumbing

    def close(self) -> None:
        if self._own_http:
            self.http.close()

    def __enter__(self) -> NseAdapter:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def warmup(self) -> None:
        """Visit the public home page once (session cookies for the JSON APIs)."""
        if self._warm:
            return
        self._warm = True
        try:
            self.http.get("/", headers=HTML_HEADERS)
        except HttpError as exc:
            log.warning("NSE warm-up failed (%s); APIs may refuse", exc)

    def _api(self, path: str, params: dict[str, Any] | None = None, *, referer: str | None = None,
             use_cache: bool = False) -> Any:
        self.warmup()
        headers = dict(API_HEADERS)
        if referer:
            headers["Referer"] = referer
        return self.http.get_json(path, params=params, headers=headers, use_cache=use_cache)

    def _archive(self, path: str, *, use_cache: bool = False) -> bytes:
        return self.http.get_bytes(self.archives_url + path, headers={"Referer": "https://www.nseindia.com/"},
                                   use_cache=use_cache)

    # ------------------------------------------------------------------ universe

    def list_companies(self, include_sme: bool = True) -> list[CompanyRecord]:
        """All NSE-listed company equities (main board; SME board when ``include_sme``)."""
        text = self._archive("/content/equities/EQUITY_L.csv", use_cache=True).decode("utf-8", "replace")
        companies = parse_equity_list(text)
        if include_sme:
            try:
                sme = self._archive("/emerge/corporates/content/SME_EQUITY_L.csv", use_cache=True)
                companies += parse_equity_list(sme.decode("utf-8", "replace"), sme=True)
            except HttpError as exc:
                log.warning("NSE SME list not available: %s", exc)
        self._companies = dedupe(companies, key=lambda r: r.isin)
        return list(self._companies)

    def _company_list(self) -> list[CompanyRecord]:
        if self._companies is None:
            self.list_companies()
        return self._companies or []

    def isin_by_symbol(self) -> dict[str, str]:
        return {lst.symbol: c.isin for c in self._company_list() for lst in c.listings if lst.exchange == EXCHANGE}

    def isin_by_name(self) -> dict[str, str]:
        return {normalize_company_name(c.name): c.isin for c in self._company_list()}

    def isin_for(self, symbol: str) -> str | None:
        return self.isin_by_symbol().get(symbol)

    def industry_classification(self, symbols: Sequence[str], *, use_cache: bool = True) -> dict[str, IndustryInfo]:
        """4-level industry per symbol from the NSE quote API (one slow call per symbol).

        Stops at the first HTTP 401/403 or robots.txt refusal and sets ``quote_refused``;
        the caller then uses another source (BSE). Returns what it got.
        """
        out: dict[str, IndustryInfo] = {}
        for symbol in symbols:
            if self.quote_refused:
                break
            try:
                data = self._api("/api/quote-equity", {"symbol": symbol},
                                 referer=f"https://www.nseindia.com/get-quotes/equity?symbol={symbol}",
                                 use_cache=use_cache)
            except RobotsDisallowed as exc:
                self.quote_refused = f"robots.txt: {exc}"
            except HttpError as exc:
                if exc.status_code in REFUSED:
                    self.quote_refused = f"HTTP {exc.status_code}"
                    log.warning("NSE quote API refused (HTTP %s); not calling it again", exc.status_code)
                else:
                    log.warning("NSE quote for %s failed: %s", symbol, exc)
                continue
            rec = parse_quote_industry(data if isinstance(data, dict) else {}, symbol)
            if rec:
                rec.isin = rec.isin or self.isin_for(symbol)
                out[symbol] = rec
        return out

    # ------------------------------------------------------------------ prices

    def daily_prices(self, trade_date: date) -> list[PriceBar]:
        """Cash-market bhavcopy (UDiFF) + delivery quantity. Holiday (file not found) -> []."""
        ymd = trade_date.strftime("%Y%m%d")
        try:
            content = self._archive(f"/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip")
        except HttpError as exc:
            if exc.status_code == 404:
                log.info("NSE bhavcopy for %s not found (holiday or not yet published)", trade_date)
                return []
            raise
        bars = [b for b in parse_udiff_bhavcopy(content, EXCHANGE) if b.trade_date == trade_date]
        try:
            text = self._archive(f"/products/content/sec_bhavdata_full_{trade_date.strftime('%d%m%Y')}.csv")
            delivery = parse_delivery(text.decode("utf-8", "replace"))
        except HttpError as exc:
            log.info("NSE delivery file for %s not available: %s", trade_date, exc)
            delivery = {}
        if delivery:
            by_symbol: dict[str, int] = {}
            for series in ("SZ", "ST", "SM", "BZ", "BE", "EQ"):  # later wins: EQ preferred
                for (sym, ser), qty in delivery.items():
                    if ser == series:
                        by_symbol[sym] = qty
            for bar in bars:
                bar.delivery_qty = by_symbol.get(bar.symbol)
        return bars

    def bhavcopy_file(self, trade_date: date) -> bytes | None:
        """Raw bhavcopy ZIP of any year (UDiFF from 2024, the old format before). Holiday -> None."""
        if trade_date.year >= 2024:
            path = f"/content/cm/BhavCopy_NSE_CM_0_0_0_{trade_date:%Y%m%d}_F_0000.csv.zip"
        else:
            mon = trade_date.strftime("%b").upper()
            path = f"/content/historical/EQUITIES/{trade_date.year}/{mon}/cm{trade_date:%d}{mon}{trade_date.year}bhav.csv.zip"
        try:
            return self._archive(path)
        except HttpError as exc:
            if exc.status_code == 404:
                return None
            raise

    # ------------------------------------------------------------------ announcements, calendar

    def announcements(self, since: datetime, until: datetime | None = None,
                      symbol: str | None = None) -> list[AnnouncementRecord]:
        """Corporate announcements (all companies, or one symbol) between ``since`` and ``until``."""
        start, end = ist_date_range(since, until)
        params: dict[str, Any] = {"index": "equities", "from_date": _nse_date(start), "to_date": _nse_date(end)}
        if symbol:
            params["symbol"] = symbol
        data = self._api("/api/corporate-announcements", params, referer=FILINGS_REFERER)
        return [a for a in parse_announcements(data, self.archives_url) if in_window(a.announced_at, since, until)]

    def event_calendar(self, from_date: date, to_date: date) -> list[EventCalendarRecord]:
        """Board meetings (results, dividends, fund raising ...) announced for the date range."""
        data = self._api("/api/event-calendar", {"index": "equities", "from_date": _nse_date(from_date),
                                                  "to_date": _nse_date(to_date)},
                         referer="https://www.nseindia.com/companies-listing/corporate-filings-event-calendar")
        recs = parse_event_calendar(data, self.isin_by_symbol())
        return [r for r in recs if from_date <= r.event_date <= to_date]

    # ------------------------------------------------------------------ filings

    def integrated_result_filings(self, symbol: str, *, page_size: int = 50, max_pages: int = 20) -> list[FilingRef]:
        out: list[FilingRef] = []
        rows_seen = 0
        for page in range(1, max_pages + 1):
            data = self._api("/api/integrated-filing-results",
                             {"index": "equities", "symbol": symbol, "type": "Integrated Filing- Financials",
                              "page": page, "size": page_size},
                             referer="https://www.nseindia.com/companies-listing/corporate-integrated-filing")
            rows = _rows(data)
            out += parse_integrated_results(rows, self.archives_url)
            rows_seen += len(rows)
            total = to_int(data.get("totalCount")) if isinstance(data, dict) else None
            if not rows or total is None or rows_seen >= total:
                break
        return out

    def legacy_result_filings(self, symbol: str, periods: Sequence[str] = ("Quarterly", "Annual")) -> list[FilingRef]:
        out: list[FilingRef] = []
        for period in periods:
            try:
                data = self._api("/api/corporates-financial-results",
                                 {"index": "equities", "symbol": symbol, "period": period},
                                 referer="https://www.nseindia.com/companies-listing/corporate-filings-financial-results")
            except HttpError as exc:
                log.warning("NSE legacy results (%s, %s) failed: %s", symbol, period, exc)
                continue
            out += parse_legacy_results(data, self.archives_url)
        return out

    def financial_result_filings(self, symbol: str, from_date: date, to_date: date) -> list[FilingRef]:
        """Result filings of one company: XBRL (integrated + old format) and result PDFs from announcements."""
        isin = self.isin_for(symbol)
        refs = self.integrated_result_filings(symbol)
        if from_date < date(2025, 4, 1):  # the old feed covers periods up to Dec 2024
            refs += self.legacy_result_filings(symbol)
        refs = [r for r in refs if r.period_end is None or from_date <= r.period_end <= to_date]
        # Result PDFs are filed up to ~60 days after the period end.
        since = datetime.combine(from_date, datetime.min.time())
        until = datetime.combine(min(to_date + timedelta(days=75), date.today()), datetime.max.time())
        try:
            anns = self.announcements(since, until, symbol=symbol)
            refs += result_pdf_filings(anns)
        except HttpError as exc:
            log.warning("NSE announcements for %s failed: %s", symbol, exc)
        for ref in refs:
            ref.isin = ref.isin or isin
            ref.symbol = ref.symbol or symbol
        refs = dedupe(refs, key=lambda f: f.url)
        return sorted(refs, key=lambda f: (f.period_end or date.min, f.published_at or _EPOCH), reverse=True)

    def annual_reports(self, symbol: str) -> list[FilingRef]:
        data = self._api("/api/annual-reports", {"index": "equities", "symbol": symbol},
                         referer="https://www.nseindia.com/companies-listing/corporate-filings-annual-reports")
        return parse_annual_reports(data, symbol=symbol, isin=self.isin_for(symbol), archives_url=self.archives_url)

    def _shareholding_data(self, symbol: str) -> Any:
        return self._api("/api/corporate-share-holdings-master", {"index": "equities", "symbol": symbol},
                         referer="https://www.nseindia.com/companies-listing/corporate-filings-shareholding-pattern")

    def shareholding(self, symbol: str, from_date: date, to_date: date) -> list[ShareholdingRecord]:
        """Promoter / public (/ employee-trust) percentages per quarter end."""
        recs = parse_shareholding(self._shareholding_data(symbol), self.isin_for(symbol),
                                  archives_url=self.archives_url)
        return [r for r in recs if from_date <= r.period_end <= to_date]

    def shareholding_filings(self, symbol: str, from_date: date | None = None,
                             to_date: date | None = None) -> list[FilingRef]:
        refs = parse_shareholding_filings(self._shareholding_data(symbol), self.isin_for(symbol), self.archives_url)
        return [r for r in refs if r.period_end is None
                or ((from_date is None or r.period_end >= from_date) and (to_date is None or r.period_end <= to_date))]

    # ------------------------------------------------------------------ ownership events

    def insider_trades(self, from_date: date, to_date: date, symbol: str | None = None) -> list[InsiderTradeRecord]:
        """SEBI PIT disclosures with trade details (``/api/corporates-pit``; NSE fills it only for older years)."""
        params: dict[str, Any] = {"index": "equities", "from_date": _nse_date(from_date), "to_date": _nse_date(to_date)}
        if symbol:
            params["symbol"] = symbol
        data = self._api("/api/corporates-pit", params,
                         referer="https://www.nseindia.com/companies-listing/corporate-filings-insider-trading")
        return parse_insider_trades(data, self.isin_by_symbol())

    def insider_trade_filings(self, from_date: date, to_date: date, symbol: str | None = None) -> list[FilingRef]:
        """Current PIT feed (``/api/corporates-pit-gg``): XBRL links per disclosure."""
        params: dict[str, Any] = {"index": "equities", "from_date": _nse_date(from_date), "to_date": _nse_date(to_date)}
        if symbol:
            params["symbol"] = symbol
        data = self._api("/api/corporates-pit-gg", params,
                         referer="https://www.nseindia.com/companies-listing/corporate-filings-insider-trading")
        return parse_insider_filings(data, self.isin_by_symbol(), self.archives_url)

    def pledges(self, symbol: str | None = None) -> list[PledgeRecord]:
        """Promoter encumbrance snapshot (all companies, or one symbol)."""
        params: dict[str, Any] = {"index": "equities"}
        if symbol:
            params["symbol"] = symbol
        data = self._api("/api/corporate-pledgedata", params,
                         referer="https://www.nseindia.com/companies-listing/corporate-filings-pledged-data")
        isin = self.isin_for(symbol) if symbol else None
        return parse_pledges(data, self.isin_by_name(), isin=isin)

    def market_deals(self) -> list[MarketDealRecord]:
        """Bulk and block deals of the latest trading day (archive CSV files)."""
        isin_map = self.isin_by_symbol()
        out: list[MarketDealRecord] = []
        for deal_type in ("bulk", "block"):
            try:
                text = self._archive(f"/content/equities/{deal_type}.csv").decode("utf-8", "replace")
            except HttpError as exc:
                log.warning("NSE %s deals file failed: %s", deal_type, exc)
                continue
            out += parse_deals_csv(text, deal_type, isin_map)
        return out
