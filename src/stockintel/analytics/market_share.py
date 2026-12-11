"""Market position (module 14): share of listed-peer revenue, company claims, industry data.

**Share of listed-peer revenue** (``market_share_listed_peers``, pct, period type Q):

    company quarter revenue / sum of quarter revenue of all peers that report that quarter

Peers = companies with the same ``industry_basic`` (NSE 4-level basic industry); when fewer than 3
companies share it, the wider ``industry`` is used. Revenue = ``FinData.quarter("revenue")`` (filed or
derived from H / 9M / FY). Each record notes the coverage (``meta.reporting`` / ``meta.peers``): only
listed companies with XBRL data count, so this is not a market share of the whole industry.
A quarter needs at least 2 reporting companies.

``market_share_change_4q`` (percentage points): share now minus share 4 quarters earlier, both computed
on the same set of peers (those reporting in both quarters), so a change in coverage does not move it.

Company claims ("largest maker of ...", "35% share") come from ``business_profile`` facts
(key ``market_share_claim``) with quote and page. Industry statistics (``industry_stat``) of the
company's industry are listed in the summary.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from stockintel.analytics.customers import parse_pct
from stockintel.analytics.timeseries import FinData, metric
from stockintel.core.contracts import MetricRecord
from stockintel.core.periods import add_months

MIN_REPORTING = 2


def quarterly_revenue(fd: FinData | None, last_n: int = 12) -> dict[date, float]:
    if fd is None or fd.empty:
        return {}
    out = {}
    for q in fd.quarter_ends("revenue")[-last_n:]:
        v = fd.quarter("revenue", q).value
        if v is not None and v > 0:
            out[q] = v
    return out


def peer_group_key(industry_basic: str | None, industry: str | None, basic_count: int) -> tuple[str, str | None]:
    """('industry_basic', name) unless the basic industry has fewer than 3 companies."""
    if industry_basic and basic_count >= 3:
        return "industry_basic", industry_basic
    if industry:
        return "industry", industry
    return "industry_basic", industry_basic


def share_series(
    target: str, revenues: Mapping[str, Mapping[date, float]], peer_count: int
) -> list[dict[str, Any]]:
    """Share of listed-peer revenue per quarter of the target (see the module docstring)."""
    mine = revenues.get(target, {})
    out = []
    for q in sorted(mine):
        reporting = {k: v[q] for k, v in revenues.items() if q in v}
        total = sum(reporting.values())
        row: dict[str, Any] = {"quarter_end": q, "reporting": len(reporting), "peers": peer_count,
                               "peer_revenue_cr": round(total / 1e7, 2)}
        if len(reporting) < MIN_REPORTING or total <= 0:
            row["share"] = None
            row["reason"] = "fewer than 2 listed peers with revenue for this quarter"
        else:
            row["share"] = mine[q] / total * 100.0
        out.append(row)
    return out


def share_change_4q(target: str, revenues: Mapping[str, Mapping[date, float]], q: date) -> tuple[float | None, int]:
    q0 = add_months(q, -12)
    both = {k: v for k, v in revenues.items() if q in v and q0 in v}
    if target not in both or len(both) < MIN_REPORTING:
        return None, len(both)
    now = both[target][q] / sum(v[q] for v in both.values()) * 100.0
    then = both[target][q0] / sum(v[q0] for v in both.values()) * 100.0
    return now - then, len(both)


def compute_market_share(
    isin: str,
    revenues: Mapping[str, Mapping[date, float]],
    *,
    peer_count: int,
    group: tuple[str, str | None],
    basis: str = "consolidated",
    claims: Sequence[Any] = (),
    industry_stats: Sequence[Any] = (),
) -> tuple[list[MetricRecord], dict[str, Any]]:
    out: list[MetricRecord] = []
    rows = share_series(isin, revenues, peer_count)
    for r in rows:
        out.append(metric(isin, "market_share_listed_peers", r["share"], r["quarter_end"], "Q", basis, "pct",
                          r.get("reason"), reporting=r["reporting"], peers=r["peers"], group_by=group[0],
                          group=group[1], coverage=round(r["reporting"] / peer_count, 3) if peer_count else None))
    if rows:
        last = rows[-1]["quarter_end"]
        ch, n = share_change_4q(isin, revenues, last)
        out.append(metric(isin, "market_share_change_4q", ch, last, "Q", basis, "pp",
                          None if ch is not None else "no comparable peer revenue 4 quarters earlier",
                          comparable_peers=n))

    def g(f: Any, k: str) -> Any:
        return f.get(k) if isinstance(f, dict) else getattr(f, k, None)

    summary = {
        "group": {"by": group[0], "name": group[1], "peers": peer_count},
        "series": [{**r, "quarter_end": r["quarter_end"].isoformat(),
                    "share": round(r["share"], 3) if r["share"] is not None else None} for r in rows],
        "claims": [{**(g(c, "value") or {}), "share_pct": parse_pct((g(c, "value") or {}).get("share_text")),
                    "quote": g(c, "quote"), "page": g(c, "page"), "document_id": g(c, "document_id")}
                   for c in claims if g(c, "key") == "market_share_claim"],
        "industry_data": [{"metric": g(s, "metric"), "period_end": str(g(s, "period_end")), "value": g(s, "value"),
                           "unit": g(s, "unit"), "source": g(s, "source"), "meta": g(s, "meta")}
                          for s in industry_stats],
        "note": "share of listed peers with XBRL revenue, not of the whole industry",
    }
    return out, summary
