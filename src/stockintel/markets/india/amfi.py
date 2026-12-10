"""AMFI half-yearly categorisation of stocks (large / mid / small cap).

Page: ``https://www.amfiindia.com/otherdata/categorisation-of-stocks`` links one workbook per half-year,
for example ``//portal.amfiindia.com/spages/AverageMarketCapitalization30Jun2026.xlsx``.
Columns: Sr. No., Company name, ISIN, BSE Symbol, BSE avg mcap, NSE Symbol, NSE avg mcap, MSEI ...,
Average of All Exchanges (Rs. Cr.), Categorization as per SEBI Circular.
"""

from __future__ import annotations

import io
import re
import warnings
from datetime import date, datetime
from typing import NamedTuple

import pandas as pd

from stockintel.core.http import HealthHook, HttpClient
from stockintel.core.logging import get_logger

log = get_logger(__name__)

PAGE = "/otherdata/categorisation-of-stocks"
_CATEGORY = {"large cap": "large", "mid cap": "mid", "small cap": "small"}


class AmfiCategory(NamedTuple):
    isin: str
    category: str  # large | mid | small
    rank: int
    avg_market_cap_cr: float | None
    company_name: str
    nse_symbol: str | None
    bse_symbol: str | None


def _file_date(url: str) -> date | None:
    m = re.search(r"(\d{1,2})[\s_-]*(Jun|June|Dec|December)[a-z]*[\s_-]*(\d{4})", url, re.I)
    if m:
        try:
            return datetime.strptime(f"{m.group(1)} {m.group(2)[:3]} {m.group(3)}", "%d %b %Y").date()
        except ValueError:
            return None
    m = re.search(r"(Jan|Jul)[a-z]*\s*-\s*(Jun|Dec)[a-z]*\s*_?(\d{4})", url.replace("%20", " "), re.I)
    if m:
        return date(int(m.group(3)), 6 if m.group(2).lower() == "jun" else 12, 30 if m.group(2).lower() == "jun" else 31)
    return None


def find_workbook_links(html: str) -> list[tuple[date, str]]:
    """(period end, absolute URL) of every categorisation workbook, newest first."""
    links = set(re.findall(r"(?:https?:)?//[a-z.]*amfiindia\.com/[^\"'\s\\]*\.xlsx", html, re.I))
    out = []
    for link in links:
        if not re.search(r"market\s*%?2?0?cap", link.replace("%20", " "), re.I):
            continue
        d = _file_date(link)
        if d:
            out.append((d, "https:" + link if link.startswith("//") else link))
    return sorted(out, reverse=True)


def parse_workbook(data: bytes) -> list[AmfiCategory]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = pd.read_excel(io.BytesIO(data), header=None)
    h = next(i for i in range(min(10, len(df))) if any("isin" in str(v).lower() for v in df.iloc[i].tolist()))
    cols = [str(c).strip().lower() for c in df.iloc[h].tolist()]

    def idx(*keys: str) -> int | None:
        return next((i for i, c in enumerate(cols) if all(k in c for k in keys)), None)

    i_rank, i_name, i_isin = idx("sr"), idx("company"), idx("isin")
    i_bse, i_nse = idx("bse symbol"), idx("nse symbol")
    i_avg, i_cat = idx("average of all"), idx("categori")
    out = []
    for n, row in enumerate(df.iloc[h + 1:].itertuples(index=False), start=1):
        v = list(row)
        isin = str(v[i_isin]).strip().upper() if i_isin is not None else ""
        cat = _CATEGORY.get(str(v[i_cat]).strip().lower()) if i_cat is not None else None
        if not re.fullmatch(r"IN[A-Z0-9]{10}", isin) or not cat:
            continue
        try:
            rank = int(float(v[i_rank])) if i_rank is not None else n
        except (TypeError, ValueError):
            rank = n
        try:
            avg = float(v[i_avg]) if i_avg is not None and not pd.isna(v[i_avg]) else None
        except (TypeError, ValueError):
            avg = None

        def sym(i: int | None, _v=v) -> str | None:
            s = str(_v[i]).strip() if i is not None and not pd.isna(_v[i]) else ""
            return s if s and s != "-" else None

        out.append(AmfiCategory(isin, cat, rank, avg, str(v[i_name]).strip(), sym(i_nse), sym(i_bse)))
    return out


class AmfiCategorisation:
    def __init__(self, http: HttpClient | None = None, *, health_hook: HealthHook | None = None):
        self._own = http is None
        self.http = http or HttpClient("amfi", health_hook=health_hook)

    def close(self) -> None:
        if self._own:
            self.http.close()

    def latest(self) -> tuple[date, str, list[AmfiCategory]]:
        """(period end, workbook URL, rows) of the newest list."""
        links = find_workbook_links(self.http.get_text(PAGE))
        if not links:
            raise RuntimeError("AMFI categorisation page has no workbook link")
        period, url = links[0]
        return period, url, parse_workbook(self.http.get_bytes(url))
