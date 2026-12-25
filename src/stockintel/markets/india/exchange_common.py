"""Shared helpers for the NSE and BSE adapters (work package A).

Pure functions only (no network): date and number parsing, UDiFF bhavcopy parsing,
merging of NSE + BSE company lists by ISIN, fiscal-period detection in free text,
stable reference ids and the industry-classification record.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from stockintel.core.contracts import CompanyRecord, ListingRecord, PriceBar
from stockintel.core.periods import month_end, quarter_end

IST = timezone(timedelta(hours=5, minutes=30), "IST")  # India has no daylight saving time

# --------------------------------------------------------------------------- dates

_DATE_FORMATS = (
    "%d-%b-%Y",  # 10-Dec-2026, 10-DEC-2026
    "%d-%m-%Y",  # 10-12-2026
    "%Y-%m-%d",  # 2026-12-10
    "%d %b %Y",  # 10 Dec 2026
    "%d/%m/%Y",  # 10/12/2026
    "%d-%b-%y",  # 08-Dec-26 (NSE SME list)
    "%Y%m%d",  # 20261210
    "%d%m%Y",  # 10122026
    "%d %B %Y",  # 10 December 2026
    "%B %d, %Y",  # December 10, 2026
)
_DATETIME_FORMATS = (
    "%d-%b-%Y %H:%M:%S",  # 10-Dec-2026 20:27:02
    "%d-%b-%Y %H:%M",  # 29-Jan-2025 17:45
    "%Y-%m-%dT%H:%M:%S.%f",  # 2026-12-10T20:35:50.16
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%d-%m-%Y %H:%M:%S",
    "%d%m%Y%H%M%S",  # 10122026202702
)


def _clean(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def parse_date(value: Any) -> date | None:
    """Parse the date formats used by NSE and BSE. Returns None for empty or unknown text."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _clean(value)
    if not text or text in ("-", "NA", "N.A.", "null", "None"):
        return None
    text = text.split("T")[0] if re.match(r"^\d{4}-\d{2}-\d{2}T", text) else text
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    dt = parse_datetime(text)
    return dt.date() if dt else None


def parse_datetime(value: Any, tz: timezone = IST) -> datetime | None:
    """Parse an exchange timestamp (Indian time) into an aware datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=tz)
    text = _clean(value)
    if not text or text == "-":
        return None
    # Python accepts at most 6 fraction digits; BSE sends 2-3.
    for fmt in _DATETIME_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return None


def ist_date_range(since: datetime, until: datetime | None) -> tuple[date, date]:
    """Calendar dates (India time) that cover ``since``..``until`` (default: now)."""
    until = until or datetime.now(UTC)
    s = since if since.tzinfo else since.replace(tzinfo=IST)
    u = until if until.tzinfo else until.replace(tzinfo=IST)
    return s.astimezone(IST).date(), u.astimezone(IST).date()


def in_window(ts: datetime | None, since: datetime, until: datetime | None) -> bool:
    if ts is None:
        return False
    s = since if since.tzinfo else since.replace(tzinfo=IST)
    if ts < s:
        return False
    if until is not None:
        u = until if until.tzinfo else until.replace(tzinfo=IST)
        if ts > u:
            return False
    return True


# --------------------------------------------------------------------------- numbers


def to_float(value: Any) -> float | None:
    text = _clean(value).replace(",", "")
    if not text or text in ("-", "NA", "N.A.", "null"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def to_int(value: Any) -> int | None:
    f = to_float(value)
    return int(round(f)) if f is not None else None


def to_decimal(value: Any) -> Decimal | None:
    text = _clean(value).replace(",", "")
    if not text or text in ("-", "NA", "N.A.", "null"):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


# --------------------------------------------------------------------------- ids and names


def stable_ref(*parts: Any, max_len: int = 160) -> str:
    """Join parts with ':'; if the result is too long, keep a prefix plus a SHA-1 hash."""
    raw = ":".join(_clean(p) for p in parts)
    if len(raw) <= max_len:
        return raw
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()
    return raw[: max_len - 41] + "#" + digest


_NAME_NOISE = re.compile(r"\b(limited|ltd|the|co|company|corporation|corp|inc|india|pvt|private)\b")


def normalize_company_name(name: str | None) -> str:
    """Lower-case name without punctuation and legal suffixes (for name matching)."""
    text = _clean(name).lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    text = _NAME_NOISE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


ISIN_RE = re.compile(r"^IN[A-Z0-9]{9}[0-9]$")


def is_company_isin(isin: str | None) -> bool:
    """True for ISINs of company securities (INE...). ETFs/MFs use INF, G-secs IN0/IN1..."""
    text = _clean(isin).upper()
    return bool(ISIN_RE.match(text)) and text.startswith("INE")


# --------------------------------------------------------------------------- companies


def merge_by_isin(*lists: Iterable[CompanyRecord]) -> list[CompanyRecord]:
    """Merge company records of several exchanges by ISIN.

    The first list wins for name, face value and the first (primary) listing; listings of
    later lists are appended; ``meta`` dictionaries are merged; empty fields are filled.
    """
    merged: dict[str, CompanyRecord] = {}
    for records in lists:
        for rec in records:
            cur = merged.get(rec.isin)
            if cur is None:
                merged[rec.isin] = rec.model_copy(deep=True)
                continue
            have = {(lst.exchange, lst.symbol) for lst in cur.listings}
            for lst in rec.listings:
                if (lst.exchange, lst.symbol) not in have:
                    cur.listings.append(lst)
            for field in ("face_value", "cin", "industry_macro", "industry_sector", "industry",
                          "industry_basic", "shares_outstanding"):
                if getattr(cur, field) is None and getattr(rec, field) is not None:
                    setattr(cur, field, getattr(rec, field))
            cur.meta = {**rec.meta, **cur.meta}
    return list(merged.values())


@dataclass
class IndustryInfo:
    """NSE/AMFI 4-level industry classification of one company."""

    isin: str | None
    symbol: str | None
    macro: str | None  # macro-economic sector, e.g. "Consumer Discretionary"
    sector: str | None  # e.g. "Automobile and Auto Components"
    industry: str | None  # e.g. "Auto Components"
    basic_industry: str | None  # e.g. "Auto Components & Equipments"
    source: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def is_empty(self) -> bool:
        return not any((self.macro, self.sector, self.industry, self.basic_industry))


def clean_label(value: Any) -> str | None:
    text = re.sub(r"\s+", " ", _clean(value))
    return text if text and text not in ("-", "NA", "N.A.") else None


# --------------------------------------------------------------------------- bhavcopy (UDiFF)

NSE_EQUITY_SERIES = ("EQ", "BE", "BZ", "SM", "ST", "SZ", "RR", "IV")  # in order of preference; RR = REIT, IV = InvIT
BSE_NON_EQUITY_GROUPS = {"F", "G", "E", "IF", "IV", "RR"}  # debt, G-sec, ETF, InvIT, REIT


def read_udiff_rows(content: bytes) -> list[dict[str, str]]:
    """Rows of a UDiFF common bhavcopy (CSV, or a ZIP holding one CSV)."""
    if content[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not names:
                return []
            content = zf.read(names[0])
    text = content.decode("utf-8-sig", errors="replace")
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(io.StringIO(text))]


def parse_udiff_bhavcopy(content: bytes, exchange: str) -> list[PriceBar]:
    """UDiFF cash-market bhavcopy -> PriceBar for company equities (one bar per ISIN).

    NSE: ``symbol`` = trading symbol. BSE: ``symbol`` = scrip code (``FinInstrmId``).
    """
    bars: dict[str, tuple[int, PriceBar]] = {}
    for row in read_udiff_rows(content):
        if row.get("FinInstrmTp", "STK") != "STK":
            continue
        isin = row.get("ISIN", "").upper()
        if not is_company_isin(isin):
            continue
        series = row.get("SctySrs", "")
        if exchange == "NSE":
            if series not in NSE_EQUITY_SERIES:
                continue
            rank = NSE_EQUITY_SERIES.index(series)
            symbol = row.get("TckrSymb", "")
        else:
            if series in BSE_NON_EQUITY_GROUPS:
                continue
            rank = 0
            symbol = row.get("FinInstrmId", "") or row.get("TckrSymb", "")
        trade_date = parse_date(row.get("TradDt"))
        if not symbol or trade_date is None:
            continue
        bar = PriceBar(
            exchange=exchange,
            symbol=symbol,
            isin=isin,
            trade_date=trade_date,
            open=to_float(row.get("OpnPric")),
            high=to_float(row.get("HghPric")),
            low=to_float(row.get("LwPric")),
            close=to_float(row.get("ClsPric")),
            prev_close=to_float(row.get("PrvsClsgPric")),
            volume=to_int(row.get("TtlTradgVol")),
            traded_value=to_float(row.get("TtlTrfVal")),
            trades=to_int(row.get("TtlNbOfTxsExctd")),
        )
        old = bars.get(isin)
        if old is None or rank < old[0]:
            bars[isin] = (rank, bar)
    return [bar for _, bar in bars.values()]


def parse_nse_legacy_bhavcopy(content: bytes) -> list[PriceBar]:
    """Old NSE bhavcopy ``cmDDMMMYYYYbhav.csv`` (before 2024) -> PriceBar, one bar per ISIN."""
    bars: dict[str, tuple[int, PriceBar]] = {}
    for row in read_udiff_rows(content):
        isin, series = row.get("ISIN", "").upper(), row.get("SERIES", "")
        trade_date, symbol = parse_date(row.get("TIMESTAMP")), row.get("SYMBOL", "")
        if series not in NSE_EQUITY_SERIES or not is_company_isin(isin) or not symbol or trade_date is None:
            continue
        rank = NSE_EQUITY_SERIES.index(series)
        bar = PriceBar(
            exchange="NSE", symbol=symbol, isin=isin, trade_date=trade_date,
            open=to_float(row.get("OPEN")), high=to_float(row.get("HIGH")), low=to_float(row.get("LOW")),
            close=to_float(row.get("CLOSE")), prev_close=to_float(row.get("PREVCLOSE")),
            volume=to_int(row.get("TOTTRDQTY")), traded_value=to_float(row.get("TOTTRDVAL")),
            trades=to_int(row.get("TOTALTRADES")),
        )
        if isin not in bars or rank < bars[isin][0]:
            bars[isin] = (rank, bar)
    return [bar for _, bar in bars.values()]


# --------------------------------------------------------------------------- fiscal periods in text

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?"
_ENDED = r"(?:ended|ending|end(?:ed)?\s+on|as\s+(?:at|on))"
_PERIOD_PATTERNS = [
    # "ended September 30, 2026" / "ended Sep 30 2026"
    re.compile(_ENDED + r"\s*(?:on\s+)?" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})"),
    # "ended 30th September, 2026" / "ended 30.09.2026" handled below
    re.compile(_ENDED + r"\s*(?:on\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r",?\s+(\d{4})"),
    # "ended September 2026" (no day)
    re.compile(_ENDED + r"\s*(?:on\s+)?" + _MON + r",?\s+(\d{4})"),
]
_NUMERIC_ENDED = re.compile(_ENDED + r"\s*(?:on\s+)?(\d{1,2})[./-](\d{1,2})[./-](\d{4})")
# "Q2 FY27", "Q3FY2026", "Q3 FY 2025-26" (the year range ends in the fiscal year)
_QUARTER_FY = re.compile(r"\bq([1-4])\s*(?:fy|f\.y\.)\s*'?(\d{2,4})(?:\s*[-\u2013/]\s*(\d{2,4}))?\b")


def period_end_from_text(text: str | None) -> date | None:
    """Find the period end named in a results / board-meeting text.

    Examples: "for the quarter ended September 30, 2026", "period ended 30th June 2026",
    "quarter ended 31.12.2025", "Q2 FY27". Returns the latest month-end found, or None.
    """
    if not text:
        return None
    low = re.sub(r"\s+", " ", text.lower())
    found: list[date] = []
    for i, pat in enumerate(_PERIOD_PATTERNS):
        for m in pat.finditer(low):
            groups = m.groups()
            try:
                if i == 0:
                    mon, _day, year = groups
                elif i == 1:
                    _day, mon, year = groups
                else:
                    mon, year = groups
                found.append(month_end(int(year), _MONTHS[mon]))
            except (KeyError, ValueError):
                continue
    for m in _NUMERIC_ENDED.finditer(low):
        day, mon, year = (int(g) for g in m.groups())
        if 1 <= mon <= 12:
            found.append(month_end(year, mon))
    for m in _QUARTER_FY.finditer(low):
        q, fy = int(m.group(1)), int(m.group(2))
        fy = fy + 2000 if fy < 100 else fy
        if m.group(3):  # "2025-26": the fiscal year is the second year
            second = int(m.group(3))
            fy = (fy // 100) * 100 + second if second < 100 else second
        found.append(quarter_end(fy, q))
    plausible = [d for d in found if 1990 <= d.year <= 2100]
    return max(plausible) if plausible else None


def period_type_from_range(start: date | None, end: date | None) -> str | None:
    """'Q', 'H', '9M' or 'FY' from the length of a reporting period."""
    if start is None or end is None:
        return None
    months = (end.year - start.year) * 12 + end.month - start.month + 1
    return {3: "Q", 6: "H", 9: "9M", 12: "FY"}.get(months)


def fiscal_year_end_from_years(from_year: Any, to_year: Any) -> date | None:
    """Annual-report years ("2025", "2026") -> fiscal year end (31 March of the end year).

    A report with the same start and end year is taken as a calendar year (31 December).
    """
    fy_to = to_int(to_year)
    fy_from = to_int(from_year)
    if fy_to is None:
        return None
    if fy_from is not None and fy_from == fy_to:
        return date(fy_to, 12, 31)
    return date(fy_to, 3, 31)


def is_quarter_end(d: date | None) -> bool:
    return d is not None and d.month in (3, 6, 9, 12) and d == month_end(d.year, d.month)


def dedupe(records: Sequence[Any], key) -> list[Any]:
    """Keep the first record for each key (order preserved)."""
    seen: set = set()
    out = []
    for rec in records:
        k = key(rec)
        if k in seen:
            continue
        seen.add(k)
        out.append(rec)
    return out


def listing(exchange: str, symbol: str, series: str | None, listed_on: date | None,
            status: str = "active") -> ListingRecord:
    return ListingRecord(exchange=exchange, symbol=symbol, series_or_group=series or None,
                         listed_on=listed_on, status=status)
