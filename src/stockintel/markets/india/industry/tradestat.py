"""Commerce Ministry Export-Import Data Bank (tradestat.commerce.gov.in): imports by HS code and country.

Page ``/eidb/commodity_wise_all_countries_import`` is a public form (no login, no captcha). The
adapter reads the form once for its CSRF token (session cookie from the public page) and posts:
``Eidbhscode_cmaci`` (HS code, 2-8 digits), ``EidbYear_cmaci`` (fiscal year start, 2024 = 2024-2025),
``EidbReport_cmaci`` (2 = US $ million, 1 = INR crore). The answer table ``#example1`` has one row per
country with the value of the previous and the selected year, a "Total" row, "India's Total" and
"%Share" (HS code share of India's total imports).

Records (``IndustryStatRecord``), one per country and fiscal year:

* ``industry_key`` - NSE basic industry from ``INDUSTRY_HS`` (or the key the caller gives)
* ``metric``       - ``import_hs<code>_<country slug>``; ``import_hs<code>_total``;
                     ``import_hs<code>_share_of_india`` (pct of India's total imports)
* ``period_end``   - 31 March of the fiscal year end; ``unit`` usd_mn or inr_cr
* ``meta``         - flow, hs_code, country (TOTAL for the total), description, growth_pct

This is industry-level data: it shows where India buys the raw material, not where one company buys.
"""

from __future__ import annotations

import io
import re
from datetime import date
from typing import Any

import pandas as pd

from stockintel.core.contracts import IndustryStatRecord
from stockintel.core.http import HttpClient
from stockintel.core.logging import get_logger
from stockintel.markets.india.industry.common import client, slug

log = get_logger(__name__)

SOURCE = "tradestat"
IMPORT_PAGE = "https://tradestat.commerce.gov.in/eidb/commodity_wise_all_countries_import"
UNITS = {"usd_mn": "2", "inr_cr": "1"}

# NSE basic industry -> key imported inputs (HS code, description). Small, hand-made table: extend it
# when a pilot company needs another industry. HS codes at 4 digits (heading level).
INDUSTRY_HS: dict[str, list[tuple[str, str]]] = {
    "Cables - Electricals": [("7403", "refined copper, unwrought"), ("7601", "unwrought aluminium"),
                             ("3901", "polymers of ethylene (PE insulation)")],
    "Heavy Electrical Equipment": [("7225", "flat-rolled alloy steel incl. electrical steel"),
                                   ("8503", "parts of motors and generators"), ("7403", "refined copper")],
    "Other Electrical Equipment": [("8541", "semiconductor devices, solar cells"), ("7403", "refined copper")],
    "Compressors, Pumps & Diesel Engines": [("8413", "pumps for liquids"), ("7224", "alloy steel semi-finished")],
    "Specialty Chemicals": [("2907", "phenols"), ("2902", "cyclic hydrocarbons")],
    "Pharmaceuticals": [("2933", "heterocyclic compounds (APIs, intermediates)"), ("2941", "antibiotics")],
    "Auto Components & Equipments": [("7208", "flat-rolled iron or steel, hot-rolled"), ("8708", "parts of motor vehicles")],
    "Carbon Black": [("2707", "coal-tar oils (carbon black feedstock)")],
    "Iron & Steel Products": [("2701", "coal"), ("7204", "ferrous scrap")],
    "Cement & Cement Products": [("2701", "coal"), ("2713", "petroleum coke")],
    "Pesticides & Agrochemicals": [("3808", "insecticides, fungicides, herbicides"), ("2933", "heterocyclic compounds")],
    "Refineries & Marketing": [("2709", "crude petroleum oils")],
    "Personal Care": [("4001", "natural rubber"), ("3402", "surface-active agents")],
    "Consumer Electronics": [("8542", "electronic integrated circuits"), ("8529", "parts for TV / radio apparatus")],
    "Civil Construction": [("7214", "bars and rods of iron or steel"), ("8429", "excavators, bulldozers")],
    "Animal Feed": [("2304", "soybean oil-cake")],
}


def fy_end(year_start: int) -> date:
    return date(year_start + 1, 3, 31)


def _num(v: Any) -> float | None:
    try:
        f = float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return None if f != f else f  # NaN


def parse_import_table(
    html: str, *, hs_code: str, industry_key: str, unit: str = "usd_mn", description: str | None = None,
    url: str | None = IMPORT_PAGE,
) -> list[IndustryStatRecord]:
    """Records from the answer page (see the module docstring)."""
    m = re.search(r'<table[^>]*id="example1".*?</table>', html, re.S | re.I)
    if not m:
        return []
    tables = pd.read_html(io.StringIO(m.group(0)))
    if not tables:
        return []
    df = tables[0]
    cols = list(df.columns)
    # MultiIndex header: ("Values in US $ Million", "2023-2024") ...
    value_cols = [c for c in cols if isinstance(c, tuple) and re.match(r"values", str(c[0]), re.I)
                  and re.match(r"\d{4}-\d{4}", str(c[1]))]
    growth_col = next((c for c in cols if isinstance(c, tuple) and re.match(r"values", str(c[0]), re.I)
                       and "growth" in str(c[1]).lower()), None)
    name_col = next((c for c in cols if "country" in str(c).lower()), cols[1] if len(cols) > 1 else cols[0])
    out: list[IndustryStatRecord] = []
    for _, row in df.iterrows():
        name = str(row[name_col]).strip()
        if not name or name.lower() == "nan":
            continue
        low = name.lower()
        if low.startswith("india"):
            continue  # India's total imports: not industry data
        for c in value_cols:
            y0 = int(str(c[1])[:4])
            v = _num(row[c])
            if low.startswith("%share"):
                metric, country, unit_out = f"import_hs{hs_code}_share_of_india", "SHARE", "pct"
            elif low == "total":
                metric, country, unit_out = f"import_hs{hs_code}_total", "TOTAL", unit
            else:
                metric, country, unit_out = f"import_hs{hs_code}_{slug(name, 40)}", name, unit
            meta: dict[str, Any] = {"flow": "import", "hs_code": hs_code, "country": country,
                                    "fiscal_year": str(c[1])}
            if description:
                meta["description"] = description
            if growth_col is not None and c == value_cols[-1] and _num(row[growth_col]) is not None:
                meta["growth_pct"] = _num(row[growth_col])
            out.append(IndustryStatRecord(industry_key=industry_key, metric=metric[:64], period_end=fy_end(y0),
                                          value=v, unit=unit_out, source=SOURCE, url=url, meta=meta))
    return out


def fetch_import_page(hs_code: str, year_start: int, unit: str = "usd_mn", http: HttpClient | None = None) -> str:
    """POST the public form (token from the form page) and return the answer HTML."""
    own = http is None
    http = http or client(SOURCE)
    try:
        page = http.get_text(IMPORT_PAGE)
        tok = re.search(r'name="_token"\s+value="([^"]+)"', page)
        if not tok:
            raise ValueError("tradestat form has no _token field (page format changed?)")
        resp = http.request("POST", IMPORT_PAGE, headers={"Referer": IMPORT_PAGE}, data={
            "_token": tok.group(1), "Eidbhscode_cmaci": hs_code, "EidbYear_cmaci": str(year_start),
            "EidbReport_cmaci": UNITS[unit]})
        return resp.text
    finally:
        if own:
            http.close()


def fetch_imports(
    hs_code: str, year_start: int, *, industry_key: str, unit: str = "usd_mn", description: str | None = None,
    http: HttpClient | None = None,
) -> list[IndustryStatRecord]:
    html = fetch_import_page(hs_code, year_start, unit, http)
    return parse_import_table(html, hs_code=hs_code, industry_key=industry_key, unit=unit, description=description)


def collect_industry(industry_key: str, year_start: int, *, unit: str = "usd_mn",
                     http: HttpClient | None = None) -> list[IndustryStatRecord]:
    """All HS codes of ``INDUSTRY_HS[industry_key]`` for one fiscal year (two years of values per call)."""
    own = http is None
    http = http or client(SOURCE)
    out: list[IndustryStatRecord] = []
    try:
        for hs, desc in INDUSTRY_HS.get(industry_key, []):
            try:
                out += fetch_imports(hs, year_start, industry_key=industry_key, unit=unit, description=desc, http=http)
            except Exception as exc:  # one HS code failing must not stop the others
                log.warning("tradestat %s %s: %s", hs, year_start, exc)
    finally:
        if own:
            http.close()
    return out
