"""BSE adapter (BSE Ltd., formerly Bombay Stock Exchange): company list, prices, filings.

Sources (all public, no login):

* JSON APIs on ``api_url`` (api.bseindia.com/BseIndiaAPI/api/...). They need a Referer /
  Origin of https://www.bseindia.com.
* UDiFF bhavcopy CSV on www.bseindia.com/download/BhavCopy/Equity/.
* Attachments: www.bseindia.com/xml-data/corpfiling/AttachLive/<file> for new filings
  (``PDFFLAG`` 0) and .../AttachHis/<file> for older ones (``PDFFLAG`` 1). Files move from
  AttachLive to AttachHis after some days, so ``raw["_attachment_alt"]`` holds the other URL.

``symbol`` for BSE is the 6-digit scrip code. The adapter only fetches and parses.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

from stockintel.core.contracts import (
    AnnouncementRecord,
    CompanyRecord,
    DocType,
    EventCalendarRecord,
    EventType,
    FilingRef,
    PeriodType,
    PriceBar,
)
from stockintel.core.http import HealthHook, HttpClient, HttpError
from stockintel.core.logging import get_logger
from stockintel.markets.india.exchange_common import (
    BSE_NON_EQUITY_GROUPS,
    IndustryInfo,
    clean_label,
    dedupe,
    in_window,
    is_company_isin,
    ist_date_range,
    listing,
    parse_date,
    parse_datetime,
    parse_udiff_bhavcopy,
    to_decimal,
    to_float,
    to_int,
)
from stockintel.markets.india.nse import result_pdf_filings

log = get_logger(__name__)

SOURCE = "bse"
EXCHANGE = "BSE"
WEB = "https://www.bseindia.com"
API_HEADERS = {"Accept": "application/json, text/plain, */*", "Referer": WEB + "/", "Origin": WEB}
ATTACH_LIVE = WEB + "/xml-data/corpfiling/AttachLive/"
ATTACH_HIS = WEB + "/xml-data/corpfiling/AttachHis/"
PAGE_SIZE = 50  # rows per page of the announcements API


def _rows(data: Any, key: str = "Table") -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict) and isinstance(data.get(key), list):
        return [r for r in data[key] if isinstance(r, dict)]
    return []


# --------------------------------------------------------------------------- parsers


def parse_scrip_list(data: Any) -> list[CompanyRecord]:
    """``ListofScripData`` (segment Equity) -> CompanyRecord with one BSE listing (symbol = scrip code)."""
    out: list[CompanyRecord] = []
    for row in _rows(data):
        isin = str(row.get("ISIN_NUMBER") or "").strip().upper()
        code = str(row.get("SCRIP_CD") or "").strip()
        group = str(row.get("GROUP") or "").strip()
        if not code or not is_company_isin(isin) or group in BSE_NON_EQUITY_GROUPS:
            continue
        if (row.get("Segment") or "Equity") != "Equity":
            continue
        status = str(row.get("Status") or "Active").strip().lower() or "active"
        out.append(
            CompanyRecord(
                isin=isin,
                name=(row.get("Issuer_Name") or row.get("Scrip_Name") or code).strip(),
                face_value=to_decimal(row.get("FACE_VALUE")),
                listings=[listing(EXCHANGE, code, group, None, status=status)],
                meta={k: v for k, v in {"bse_scrip_id": row.get("scrip_id"),
                                        "bse_mktcap_cr": to_float(row.get("Mktcap"))}.items() if v is not None},
            )
        )
    return dedupe(out, key=lambda r: r.isin)


def parse_comheader(data: dict[str, Any], scrip_code: str) -> IndustryInfo | None:
    """``ComHeadernew`` -> 4-level industry (Sector, IndustryNew, IGroup, ISubGroup).

    BSE uses the same 4-level scheme as NSE / AMFI: macro sector > sector > industry > basic industry.
    """
    rec = IndustryInfo(
        isin=(str(data.get("ISIN") or "").strip().upper() or None),
        symbol=scrip_code,
        macro=clean_label(data.get("Sector")),
        sector=clean_label(data.get("IndustryNew")),
        industry=clean_label(data.get("IGroup")),
        basic_industry=clean_label(data.get("ISubGroup")),
        source=SOURCE,
    )
    return None if rec.is_empty else rec


def bse_attachment_urls(name: str | None, pdf_flag: Any) -> tuple[str | None, str | None]:
    """(primary, alternative) attachment URLs for an announcement."""
    name = (name or "").strip()
    if not name:
        return None, None
    if name.startswith(("http://", "https://")):
        return name, None
    flag = to_int(pdf_flag)
    if flag == 0:
        return ATTACH_LIVE + name, ATTACH_HIS + name
    return ATTACH_HIS + name, ATTACH_LIVE + name


_SUBJECT_PREFIX = re.compile(r"^.{1,200}? - \d{6} - ")


def parse_announcements(data: Any, isin_by_code: dict[str, str]) -> tuple[list[AnnouncementRecord], int | None]:
    """``AnnSubCategoryGetData`` page -> (AnnouncementRecord list, total row count)."""
    out: list[AnnouncementRecord] = []
    for row in _rows(data):
        ref = str(row.get("NEWSID") or "").strip()
        announced = parse_datetime(row.get("DissemDT")) or parse_datetime(row.get("NEWS_DT")) \
            or parse_datetime(row.get("DT_TM"))
        if not ref or announced is None:
            continue
        code = str(row.get("SCRIP_CD") or "").strip()
        url, alt = bse_attachment_urls(row.get("ATTACHMENTNAME"), row.get("PDFFLAG"))
        subject = _SUBJECT_PREFIX.sub("", str(row.get("NEWSSUB") or "")).strip() or None
        more, headline = clean_label(row.get("MORE")), clean_label(row.get("HEADLINE"))
        raw = dict(row)
        if alt:
            raw["_attachment_alt"] = alt
        out.append(
            AnnouncementRecord(
                exchange=EXCHANGE,
                exchange_ref=ref,
                symbol=code or None,
                isin=isin_by_code.get(code),
                company_name=clean_label(row.get("SLONGNAME")),
                category=clean_label(row.get("CATEGORYNAME")),
                subcategory=clean_label(row.get("SUBCATNAME")),
                subject=subject,
                body=more or headline,
                announced_at=announced,
                attachment_url=url,
                raw=raw,
            )
        )
    total = None
    if isinstance(data, dict) and isinstance(data.get("Table1"), list) and data["Table1"]:
        total = to_int(data["Table1"][0].get("ROWCNT"))
    return dedupe(out, key=lambda r: r.exchange_ref), total


def parse_forthcoming_results(data: Any, isin_by_code: dict[str, str]) -> list[EventCalendarRecord]:
    """``Corpforthresults`` -> result board meetings (BSE does not name the quarter here)."""
    out: list[EventCalendarRecord] = []
    for row in _rows(data):
        when = parse_date(row.get("meeting_date"))
        code = str(row.get("scrip_Code") or "").strip()
        if when is None or not code:
            continue
        out.append(
            EventCalendarRecord(
                exchange=EXCHANGE,
                symbol=code,
                isin=isin_by_code.get(code),
                event_type=EventType.RESULTS.value,
                event_date=when,
                purpose="Financial Results",
                period_end=None,
                raw=row,
            )
        )
    return out


def parse_annual_reports(data: Any, scrip_code: str, isin: str | None = None) -> list[FilingRef]:
    """``AnnualReport_New`` -> FilingRef (``Year`` 2026 = fiscal year ending 31 March 2026)."""
    out: list[FilingRef] = []
    for row in _rows(data):
        url = str(row.get("PDFDownload") or "").strip()
        year = to_int(row.get("Year"))
        if not url.startswith("http"):
            continue
        out.append(
            FilingRef(
                url=url,
                doc_type=DocType.ANNUAL_REPORT.value,
                source=SOURCE,
                isin=isin,
                symbol=scrip_code,
                title=f"Annual Report {year} - {row.get('scrip_name') or ''}".strip(" -"),
                published_at=parse_datetime(row.get("Fld_AuthoriseDate")),
                period_end=date(year, 3, 31) if year else None,
                period_type=PeriodType.YEAR.value,
                meta={"status": row.get("status"), "resubmitted": row.get("Fld_ReSubmit"),
                      "resubmit_reason": (row.get("Fld_ResubReason") or "").strip() or None},
            )
        )
    return dedupe(out, key=lambda f: f.url)


# --------------------------------------------------------------------------- adapter


class BseAdapter:
    """BSE Ltd. Implements the ``ExchangeAdapter`` methods that BSE serves publicly
    (no shareholding summary or surveillance here)."""

    name = SOURCE
    exchange = EXCHANGE

    def __init__(self, http: HttpClient | None = None, *, health_hook: HealthHook | None = None,
                 cache_ttl_hours: float | None = None):
        self.http = http or HttpClient(SOURCE, health_hook=health_hook, cache_ttl_hours=cache_ttl_hours)
        self._own_http = http is None
        self.api = str(self.http.cfg.get("api_url") or "https://api.bseindia.com").rstrip("/") + "/BseIndiaAPI/api"
        self._companies: list[CompanyRecord] | None = None

    def close(self) -> None:
        if self._own_http:
            self.http.close()

    def __enter__(self) -> BseAdapter:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _api(self, endpoint: str, params: dict[str, Any] | None = None, *, use_cache: bool = False) -> Any:
        return self.http.get_json(f"{self.api}/{endpoint}/w", params=params, headers=API_HEADERS,
                                  use_cache=use_cache)

    # ------------------------------------------------------------------ universe

    def list_companies(self) -> list[CompanyRecord]:
        """All active BSE equity scrips with ISIN (ETFs, debt and InvITs removed)."""
        data = self._api("ListofScripData", {"Group": "", "Scripcode": "", "industry": "", "segment": "Equity",
                                             "status": "Active"}, use_cache=True)
        self._companies = parse_scrip_list(data)
        return list(self._companies)

    def _company_list(self) -> list[CompanyRecord]:
        if self._companies is None:
            self.list_companies()
        return self._companies or []

    def isin_by_code(self) -> dict[str, str]:
        return {lst.symbol: c.isin for c in self._company_list() for lst in c.listings if lst.exchange == EXCHANGE}

    def code_by_isin(self) -> dict[str, str]:
        return {isin: code for code, isin in self.isin_by_code().items()}

    def industry_classification(self, scrip_codes: Sequence[str], *, use_cache: bool = True) -> dict[str, IndustryInfo]:
        """4-level industry per scrip code (``ComHeadernew``, one call per scrip)."""
        out: dict[str, IndustryInfo] = {}
        for code in scrip_codes:
            try:
                data = self._api("ComHeadernew", {"quotetype": "EQ", "scripcode": code, "seriesid": ""},
                                 use_cache=use_cache)
            except HttpError as exc:
                log.warning("BSE header for %s failed: %s", code, exc)
                continue
            rec = parse_comheader(data if isinstance(data, dict) else {}, code)
            if rec:
                out[code] = rec
        return out

    # ------------------------------------------------------------------ prices

    def daily_prices(self, trade_date: date) -> list[PriceBar]:
        """UDiFF equity bhavcopy. Holiday (file not found) -> []."""
        url = f"{WEB}/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{trade_date.strftime('%Y%m%d')}_F_0000.CSV"
        try:
            content = self.http.get_bytes(url, headers={"Referer": WEB + "/"})
        except HttpError as exc:
            if exc.status_code == 404:
                log.info("BSE bhavcopy for %s not found (holiday or not yet published)", trade_date)
                return []
            raise
        if content.lstrip()[:1] == b"<":  # an HTML error page instead of the CSV
            log.info("BSE bhavcopy for %s: got HTML, treating as not available", trade_date)
            return []
        return [b for b in parse_udiff_bhavcopy(content, EXCHANGE) if b.trade_date == trade_date]

    # ------------------------------------------------------------------ announcements, calendar

    def announcements(self, since: datetime, until: datetime | None = None, symbol: str | None = None,
                      *, category: str = "-1", max_pages: int = 400) -> list[AnnouncementRecord]:
        """Corporate announcements (all scrips, or one scrip code) between ``since`` and ``until``."""
        start, end = ist_date_range(since, until)
        isin_map = self.isin_by_code()
        out: list[AnnouncementRecord] = []
        for page in range(1, max_pages + 1):
            data = self._api("AnnSubCategoryGetData", {
                "pageno": page, "strCat": category, "strPrevDate": start.strftime("%Y%m%d"),
                "strScrip": symbol or "", "strSearch": "P", "strToDate": end.strftime("%Y%m%d"),
                "strType": "C", "subcategory": "-1",
            })
            recs, total = parse_announcements(data, isin_map)
            out += recs
            if not recs or total is None or page * PAGE_SIZE >= total:
                break
        out = dedupe(out, key=lambda r: r.exchange_ref)
        return [a for a in out if in_window(a.announced_at, since, until)]

    def event_calendar(self, from_date: date, to_date: date) -> list[EventCalendarRecord]:
        """Forthcoming result board meetings."""
        data = self._api("Corpforthresults", {"fromdate": from_date.strftime("%Y%m%d"), "scripcode": "",
                                              "todate": to_date.strftime("%Y%m%d")})
        recs = parse_forthcoming_results(data, self.isin_by_code())
        return [r for r in recs if from_date <= r.event_date <= to_date]

    # ------------------------------------------------------------------ filings

    def financial_result_filings(self, symbol: str, from_date: date, to_date: date) -> list[FilingRef]:
        """Result PDFs of one scrip from announcements of category "Result".

        BSE XBRL result files are not in a public JSON API that this adapter knows; use NSE for XBRL.
        """
        since = datetime.combine(from_date, datetime.min.time())
        until = datetime.combine(min(to_date + timedelta(days=75), date.today()), datetime.max.time())
        anns = self.announcements(since, until, symbol=symbol, category="Result")
        refs = result_pdf_filings(anns, source=SOURCE)
        isin = self.isin_by_code().get(symbol)
        for ref in refs:
            ref.isin = ref.isin or isin
            if ref.period_end is not None and not (from_date <= ref.period_end <= to_date):
                ref.meta["outside_range"] = True
        return [r for r in refs if not r.meta.get("outside_range")]

    def annual_reports(self, symbol: str) -> list[FilingRef]:
        data = self._api("AnnualReport_New", {"scripcode": symbol})
        return parse_annual_reports(data, symbol, self.isin_by_code().get(symbol))
