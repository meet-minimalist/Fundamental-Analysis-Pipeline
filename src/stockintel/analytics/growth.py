"""Growth metrics (percent): YoY, QoQ, TTM YoY, 3Y / 5Y CAGR, segment revenue YoY.

Metric names (period type in brackets):

* ``revenue_yoy_q``, ``ebitda_yoy_q``, ``pat_yoy_q``, ``eps_yoy_q``   [Q]  latest quarter vs same quarter last year
* ``revenue_qoq``, ``pat_qoq``                                     [Q]
* ``revenue_yoy_ttm``, ``ebitda_yoy_ttm``, ``pat_yoy_ttm``          [TTM]
* ``revenue_cagr_3y``, ``revenue_cagr_5y``, ``pat_cagr_3y``, ``ebitda_cagr_3y``, ``eps_cagr_3y``  [FY]
* ``seg_rev_yoy:<segment>``                                       [Q]  per reported segment

For banks, "revenue" is total income; ``ebitda`` metrics are skipped for banks and NBFCs.
"""

from __future__ import annotations

from stockintel.analytics.timeseries import FinData, cagr, growth, metric
from stockintel.core.contracts import AccountingTemplate, MetricRecord
from stockintel.core.periods import add_months


def compute_growth(fd: FinData, isin: str) -> list[MetricRecord]:
    out: list[MetricRecord] = []
    b = fd.basis
    financial = fd.template in (AccountingTemplate.BANK.value, AccountingTemplate.NBFC.value)
    items = [("revenue", "revenue"), ("pat", "pat")] + ([] if financial else [("ebitda", "ebitda")])
    q = fd.latest_quarter("revenue")
    if q is None:
        return out
    year_ago = add_months(q, -12)
    for item, name in items:
        cur, prev = fd.quarter(item, q), fd.quarter(item, year_ago)
        v, why = growth(cur.value, prev.value)
        out.append(metric(isin, f"{name}_yoy_q", v, q, "Q", b, "pct", why, current=cur.value, previous=prev.value))
        cur_t, prev_t = fd.ttm(item, q), fd.ttm(item, year_ago)
        v, why = growth(cur_t.value, prev_t.value)
        out.append(metric(isin, f"{name}_yoy_ttm", v, q, "TTM", b, "pct", why, current=cur_t.value,
                          previous=prev_t.value, how=cur_t.how or None))
    eps_cur, eps_prev = fd.get("eps_basic", "Q", q), fd.get("eps_basic", "Q", year_ago)
    v, why = growth(eps_cur, eps_prev)
    out.append(metric(isin, "eps_yoy_q", v, q, "Q", b, "pct", why))
    prev_q = fd.quarter_ends("revenue")
    prev_q = [d for d in prev_q if d < q]
    for item in ("revenue", "pat"):
        cur = fd.quarter(item, q).value
        pq = fd.quarter(item, prev_q[-1]).value if prev_q and (q - prev_q[-1]).days < 100 else None
        v, why = growth(cur, pq)
        out.append(metric(isin, f"{item}_qoq", v, q, "Q", b, "pct", why))

    fys = fd.fy_ends("revenue")
    last_fy = fys[-1] if fys else None
    for item, years in (("revenue", 3), ("revenue", 5), ("pat", 3), ("ebitda", 3), ("eps_basic", 3)):
        if item == "ebitda" and financial:
            continue
        name = f"{'eps' if item == 'eps_basic' else item}_cagr_{years}y"
        if last_fy is None:
            out.append(metric(isin, name, None, q, "FY", b, "pct", "no fiscal-year data"))
            continue
        start_fy = add_months(last_fy, -12 * years)
        if item == "eps_basic":
            end_v, start_v = fd.get(item, "FY", last_fy), fd.get(item, "FY", start_fy)
        else:
            end_v, start_v = fd.fy(item, last_fy).value, fd.fy(item, start_fy).value
        if start_v is None:
            out.append(metric(isin, name, None, last_fy, "FY", b, "pct", f"no value for FY ending {start_fy}"))
            continue
        v, why = cagr(start_v, end_v, years)
        out.append(metric(isin, name, v, last_fy, "FY", b, "pct", why, start=start_v, end=end_v))

    cur_seg = fd.segments.get(("segment_revenue", "Q", q), {})
    old_seg = fd.segments.get(("segment_revenue", "Q", year_ago), {})
    for seg, value in cur_seg.items():
        v, why = growth(value, old_seg.get(seg))
        out.append(metric(isin, f"seg_rev_yoy:{seg}", v, q, "Q", b, "pct", why, segment=seg, current=value))
    return out
