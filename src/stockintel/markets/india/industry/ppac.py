"""PPAC (Petroleum Planning & Analysis Cell): monthly consumption of petroleum products in India.

The public page ``https://ppac.gov.in/consumption/products-wise`` loads its table from
``/AjaxController/getConsumptionPetroleumProductsData`` (POST ``financialYear=2025-2026``,
``reportBy=1`` ('000 metric tonnes), ``pageId=43``). The answer is JSON: one row per product with
April ... March values and a total; note rows follow.

Records: ``industry_key`` for each product from ``PRODUCT_INDUSTRY`` (default "Refineries & Marketing"),
``metric = consumption_<product>`` (``consumption_total`` for the total), period_end = month end, unit
"000 tonnes". Months without data (0 in a running year) are skipped.
"""

from __future__ import annotations

import calendar
import json
import re
from datetime import date
from typing import Any

from stockintel.core.contracts import IndustryStatRecord
from stockintel.core.http import HttpClient
from stockintel.markets.india.industry.common import client, slug

SOURCE = "ppac"
PAGE = "https://ppac.gov.in/consumption/products-wise"
DATA_URL = "https://ppac.gov.in/AjaxController/getConsumptionPetroleumProductsData"
PAGE_ID = "43"
DEFAULT_INDUSTRY = "Refineries & Marketing"
PRODUCT_INDUSTRY = {"lubricants & greases": "Lubricants", "bitumen": "Civil Construction",
                    "petroleum coke": "Cement & Cement Products", "atf": "Airline"}
INDUSTRY_KEYS = sorted({DEFAULT_INDUSTRY, *PRODUCT_INDUSTRY.values()})
FY_MONTHS = ["april", "may", "june", "july", "august", "september", "october", "november", "december",
             "january", "february", "march"]


def parse_consumption(data: dict[str, Any] | str, financial_year: str, *, url: str = PAGE) -> list[IndustryStatRecord]:
    """Records from the JSON answer of ``financial_year`` ('2025-2026')."""
    if isinstance(data, str):
        data = json.loads(data)
    rows = data.get("result") or {}
    rows = rows.values() if isinstance(rows, dict) else rows
    y0 = int(financial_year[:4])
    out: list[IndustryStatRecord] = []
    for r in rows:
        title = re.sub(r"<[^>]+>", "", str(r.get("title") or "")).strip()
        if not title or r.get("colspan") or title.upper().startswith(("NOTE", "PS")):
            continue
        product = "total" if title.upper() == "TOTAL" else title
        key = PRODUCT_INDUSTRY.get(product.lower(), DEFAULT_INDUSTRY)
        for i, mname in enumerate(FY_MONTHS):
            v = r.get(mname)
            try:
                val = float(v)
            except (TypeError, ValueError):
                continue
            if val == 0:
                continue  # month not published yet
            year = y0 if i < 9 else y0 + 1
            month = (i + 3) % 12 + 1
            out.append(IndustryStatRecord(
                industry_key=key, metric=f"consumption_{slug(product, 50)}", value=val, unit="000 tonnes",
                period_end=date(year, month, calendar.monthrange(year, month)[1]), source="ppac", url=url,
                meta={"product": title, "financial_year": financial_year, "file": r.get("file_name")}))
    return out


def fetch_consumption(financial_year: str, http: HttpClient | None = None) -> list[IndustryStatRecord]:
    own = http is None
    http = http or client(SOURCE)
    try:
        resp = http.request("POST", DATA_URL, data={"financialYear": financial_year, "reportBy": "1", "pageId": PAGE_ID},
                            headers={"X-Requested-With": "XMLHttpRequest", "Referer": PAGE})
        return parse_consumption(resp.text, financial_year)
    finally:
        if own:
            http.close()
