"""AMFI monthly report: mutual-fund industry AUM, folios and flows (industry of asset managers).

File: ``https://portal.amfiindia.com/spages/am{mon}{yyyy}repo.xls`` (for example ``amoct2026repo.xls``),
public, one per month. Rows: scheme categories grouped as I Debt, II Equity, III Hybrid, IV Life
cycle, V Solution oriented, VI Index funds, VII ETFs, VIII Overseas FoF, with "Sub Total" rows and a
"Grand Total". Columns: schemes, folios, funds mobilised, redemptions, net inflow, net AUM, average
net AUM (INR crore).

Records (``industry_key = "Asset Management Company"``, period_end = month end, unit "INR crore"
except folios): ``mf_aum_total``, ``mf_aaum_total``, ``mf_net_inflow_total``, ``mf_folios_total``,
and ``mf_aum_<group>`` / ``mf_net_inflow_<group>`` for debt, equity, hybrid, index, etf.
An asset manager's own AUM divided by ``mf_aaum_total`` gives its market share.
"""

from __future__ import annotations

import calendar
import io
import re
import warnings
from datetime import date

import pandas as pd

from stockintel.core.contracts import IndustryStatRecord
from stockintel.core.http import HttpClient
from stockintel.markets.india.industry.common import client

SOURCE = "amfi"
INDUSTRY_KEY = "Asset Management Company"
URL = "https://portal.amfiindia.com/spages/am{mon}{year}repo.xls"
GROUPS = {"sub total - i": "debt", "sub total - ii": "equity", "sub total - iii": "hybrid",
          "sub total - vi": "index", "sub total - vii": "etf"}
_COLS = {"folios": r"no\.? of folios", "net_inflow": r"net inflow", "aum": r"^net assets under management",
         "aaum": r"average net assets"}
_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}


def report_url(year: int, month: int) -> str:
    return URL.format(mon=calendar.month_abbr[month].lower(), year=year)


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def parse_monthly_report(content: bytes, *, period_end: date | None = None, url: str | None = None) -> list[IndustryStatRecord]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = pd.read_excel(io.BytesIO(content), header=None, dtype=object)
    def cell(v: object) -> str:
        return "" if v is None or (isinstance(v, float) and v != v) else str(v).strip()

    texts = [" ".join(t for t in (cell(v) for v in row) if t) for row in df.itertuples(index=False)]
    if period_end is None:
        for t in texts[:5]:
            mt = re.search(r"month of\s+([A-Za-z]+)[,\s]+(\d{4})", t)
            if mt and mt.group(1).lower() in _MONTHS:
                period_end = _month_end(int(mt.group(2)), _MONTHS[mt.group(1).lower()])
                break
    if period_end is None:
        raise ValueError("AMFI report: month not found; pass period_end")
    header_idx = next(i for i, t in enumerate(texts) if re.search(r"scheme name", t, re.I))
    header = [cell(v).lower() for v in df.iloc[header_idx]]
    col: dict[str, int] = {}
    for key, pat in _COLS.items():
        for j, h in enumerate(header):
            if re.search(pat, h):
                col.setdefault(key, j)
    out: list[IndustryStatRecord] = []

    def num(v: object) -> float | None:
        try:
            f = float(str(v).replace(",", ""))
        except ValueError:
            return None
        return None if f != f else f

    for i in range(header_idx + 1, len(df)):
        row = df.iloc[i]
        label = " ".join(t for t in (cell(v) for v in row.iloc[:2]) if t).lower()
        label = re.sub(r"\s+", " ", label).strip()
        group = None
        if label.startswith("grand total"):
            group = "total"
        else:
            for k, g in GROUPS.items():
                if label == k or label.startswith(k + " "):
                    group = g
        if group is None:
            continue
        for key, j in col.items():
            v = num(row.iloc[j])
            if v is None or (group != "total" and key in ("folios", "aaum")):
                continue
            out.append(IndustryStatRecord(
                industry_key=INDUSTRY_KEY, metric=f"mf_{key}_{group}", period_end=period_end, value=v,
                unit="count" if key == "folios" else "INR crore", source="amfi_monthly", url=url,
                meta={"row": label}))
    return out


def fetch_month(year: int, month: int, http: HttpClient | None = None) -> list[IndustryStatRecord]:
    url = report_url(year, month)
    own = http is None
    http = http or client(SOURCE)
    try:
        content = http.get_bytes(url)
    finally:
        if own:
            http.close()
    return parse_monthly_report(content, period_end=_month_end(year, month), url=url)
