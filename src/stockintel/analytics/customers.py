"""Customers (module 10): concentration, geography, exports, government dependence.

Inputs: validated facts of module ``customers`` (``extract/customers.py``), XBRL revenue and segment
facts (``FinData``). Shares are parsed in code; an amount ("Rs 450 crore from one customer") is divided
by the fiscal-year revenue from XBRL of the same year.

``customer_concentration`` (pct of revenue; lower is better) - documented formula, first rule that applies:

1. **Ind AS 108** - sum of the revenue shares of all customers that each give 10% or more of revenue
   (``major_customer`` facts). ``meta.method = "ind_as_108_sum"``.
2. **Top-N** - the share of the top N customers with the smallest disclosed N (``top_customers_share``).
   ``meta.method = "top_n"``, ``meta.n``.
3. **No major customer** - the company states that no single customer gives 10% or more of revenue:
   value 0, ``meta.method = "no_customer_above_10pct"`` (an upper bound: each customer is below 10%).
4. Otherwise None with reason "not disclosed".

Other metrics (FY): ``export_share`` (pct; XBRL geographic segments when present, else disclosed share
or export amount / revenue), ``government_revenue_share`` (pct, when disclosed),
``major_customer_count`` (number of customers >= 10%).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from typing import Any

from stockintel.analytics.order_book import CRORE, parse_amounts
from stockintel.analytics.timeseries import FinData, metric
from stockintel.core.contracts import MetricRecord

_PCT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*(?:%|per\s*cent|percent|pct)", re.I)
_LIMIT = re.compile(r"more than|over|above|exceed|at least|>|or more", re.I)
_WORD_N = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
           "ten": 10, "fifteen": 15, "twenty": 20}
DOMESTIC = re.compile(r"\b(india|domestic|within india|in india)\b", re.I)
FOREIGN = re.compile(r"outside india|overseas|export|rest of (the )?world|international|foreign|abroad|"
                     r"\b(usa|u\.s\.a|united states|europe|america|africa|asia|middle east|uk|china|japan)\b", re.I)


def parse_pct(text: str | None) -> float | None:
    """First percentage in the text: '23.4%', '40 per cent', 'about 12 percent'."""
    if not text:
        return None
    m = _PCT.search(text)
    if not m:
        return None
    v = float(m.group(1))
    return v if 0 <= v <= 100 else None


def parse_n(text: str | None) -> int | None:
    if not text:
        return None
    m = re.search(r"\d+", text)
    if m:
        return int(m.group(0))
    for w, n in _WORD_N.items():
        if re.search(rf"\b{w}\b", text, re.I):
            return n
    return None


def _get(f: Any, k: str) -> Any:
    return f.get(k) if isinstance(f, dict) else getattr(f, k, None)


def _fy_revenue_cr(fd: FinData | None, period_end: date | None) -> tuple[float | None, date | None]:
    if fd is None or fd.empty:
        return None, None
    ends = fd.fy_ends("revenue")
    if not ends:
        return None, None
    e = period_end if period_end in ends else max(ends)
    v = fd.fy("revenue", e).value
    return (v / CRORE if v else None), e


def share_pct(value: dict[str, Any], revenue_cr: float | None) -> tuple[float | None, str]:
    """Share of revenue from ``share_text``; else ``amount_text`` / revenue.

    "More than 10%" is only the disclosure limit, so an amount is better when there is one."""
    p = parse_pct(value.get("share_text"))
    amts = parse_amounts(value.get("amount_text"))
    only_limit = bool(_LIMIT.search(value.get("share_text") or ""))
    if p is not None and not (only_limit and amts and revenue_cr):
        return p, "disclosed share"
    if amts and revenue_cr:
        return amts[0].value_cr / revenue_cr * 100.0, "amount / XBRL revenue"
    return None, "no share or amount"


CONCENTRATION_KEYS = ("major_customer", "top_customers_share", "no_major_customer")


def latest_facts(facts: Sequence[Any], keys: Sequence[str]) -> tuple[list[Any], date | None]:
    """Facts with one of ``keys`` from the newest period that has such a fact, and that period.

    A newer document without this information must not hide the value of the last annual report.
    When consolidated and standalone facts exist, only the consolidated ones are used."""
    hits = [f for f in facts if _get(f, "key") in keys]
    ends = [_get(f, "period_end") for f in hits if _get(f, "period_end")]
    if ends:
        hits = [f for f in hits if _get(f, "period_end") == max(ends)]
    bases = [(_get(f, "value") or {}).get("basis") for f in hits]
    if "consolidated" in bases:
        hits = [f for f, b in zip(hits, bases, strict=True) if b != "standalone"]
    return hits, max(ends) if ends else None


def customer_concentration(
    facts: Sequence[Any], fd: FinData | None = None, period_end: date | None = None
) -> tuple[float | None, dict[str, Any]]:
    """(value pct, meta) - see the module docstring for the formula."""
    rev_cr, fy = _fy_revenue_cr(fd, period_end)
    majors = [f for f in facts if _get(f, "key") == "major_customer"]
    shares, parts, seen = [], [], {}
    for f in majors:
        v = _get(f, "value") or {}
        s, how = share_pct(v, rev_cr)
        if s is not None and s >= 9.95:
            # the same customer is in the standalone and in the consolidated notes (two pages)
            who = ((v.get("name") or "").strip().lower(), round(s, 1))
            if seen.setdefault(who, _get(f, "page")) != _get(f, "page"):
                continue
            shares.append(s)
            parts.append({"name": v.get("name"), "share_pct": round(s, 2), "how": how, "page": _get(f, "page")})
    if shares:
        return min(100.0, sum(shares)), {"method": "ind_as_108_sum", "customers": parts, "revenue_fy": fy and fy.isoformat()}
    tops = []
    for f in facts:
        if _get(f, "key") == "top_customers_share":
            v = _get(f, "value") or {}
            n, s = parse_n(v.get("n_text")), parse_pct(v.get("share_text"))
            if n and s is not None:
                tops.append((n, s, _get(f, "page")))
    if tops:
        n, s, page = sorted(tops)[0]
        return s, {"method": "top_n", "n": n, "page": page}
    if any(_get(f, "key") == "no_major_customer" for f in facts):
        return 0.0, {"method": "no_customer_above_10pct", "note": "upper bound: each customer is below 10% of revenue"}
    return None, {"reason": "not disclosed"}


def export_share_from_segments(fd: FinData | None) -> tuple[float | None, date | None, dict[str, Any]]:
    """Share of revenue outside India from XBRL segment facts with geographic member names."""
    if fd is None:
        return None, None, {}
    best: tuple[date, float, dict[str, float]] | None = None
    for (item, ptype, end), dims in fd.segments.items():
        if item not in ("segment_revenue", "segment_revenue_from_operations") or ptype != "FY":
            continue
        dom = {k: v for k, v in dims.items() if DOMESTIC.search(k) and not FOREIGN.search(k)}
        frn = {k: v for k, v in dims.items() if FOREIGN.search(k)}
        if not dom or not frn:
            continue
        total = sum(dom.values()) + sum(frn.values())
        if total > 0 and (best is None or end > best[0]):
            best = (end, sum(frn.values()) / total * 100.0, {**dom, **frn})
    if best is None:
        return None, None, {}
    return best[1], best[0], {"segments": {k: round(v / CRORE, 2) for k, v in best[2].items()}}


def compute_customer_metrics(
    isin: str, facts: Sequence[Any], fd: FinData | None, *, today: date | None = None
) -> tuple[list[MetricRecord], dict[str, Any]]:
    basis = fd.basis if fd is not None else "consolidated"
    facts = [f for f in facts if _get(f, "module") in (None, "customers")]
    periods = sorted({_get(f, "period_end") for f in facts if _get(f, "period_end")})
    fy_ends = fd.fy_ends("revenue") if fd is not None and not fd.empty else []
    pe = periods[-1] if periods else (fy_ends[-1] if fy_ends else (today or date.today()))
    latest = [f for f in facts if _get(f, "period_end") in (pe, None)] or list(facts)
    out: list[MetricRecord] = []
    conc, conc_end = latest_facts(facts, CONCENTRATION_KEYS)
    conc_end = conc_end or pe
    value, meta = customer_concentration(conc, fd, conc_end)
    reason = meta.pop("reason", None)
    out.append(metric(isin, "customer_concentration", value, conc_end, "FY", basis, "pct", reason,
                      formula="Ind AS 108 sum of customers >= 10%; else top-N share; else 0 if none >= 10%", **meta))
    if meta.get("method") == "ind_as_108_sum":
        out.append(metric(isin, "major_customer_count", float(len(meta["customers"])), conc_end, "FY", basis, "count"))

    exp, exp_end, exp_meta = export_share_from_segments(fd)
    if exp is not None:
        out.append(metric(isin, "export_share", exp, exp_end, "FY", basis, "pct", source="xbrl segments", **exp_meta))
    else:
        exports, exp_end = latest_facts(facts, ("export_share",))
        if not exports:
            exports, exp_end = latest_facts(facts, ("geography_revenue",))
        exp_end = exp_end or pe
        rev_cr, _fy = _fy_revenue_cr(fd, exp_end)
        cand = None
        for f in exports:
            v = _get(f, "value") or {}
            if _get(f, "key") == "export_share" or _get(f, "key") == "geography_revenue" and FOREIGN.search(v.get("region", "")):
                s, how = share_pct(v, rev_cr)
            else:
                continue
            if s is not None and cand is None:
                cand = (s, how, _get(f, "page"))
        out.append(metric(isin, "export_share", cand[0] if cand else None, exp_end, "FY", basis, "pct",
                          None if cand else "not disclosed", source=cand[1] if cand else None,
                          page=cand[2] if cand else None))
    gov = next((parse_pct((_get(f, "value") or {}).get("share_text")) for f in latest
                if _get(f, "key") == "government_share" and parse_pct((_get(f, "value") or {}).get("share_text"))
                is not None), None)
    if gov is not None:
        out.append(metric(isin, "government_revenue_share", gov, pe, "FY", basis, "pct", source="disclosed share"))

    summary = {
        "concentration": {"value": value, **meta, **({"reason": reason} if reason else {})},
        "major_customers": [(_get(f, "value") or {}) | {"page": _get(f, "page")} for f in latest
                            if _get(f, "key") == "major_customer"],
        "named_customers": sorted({(_get(f, "value") or {}).get("name", "") for f in facts
                                   if _get(f, "key") == "named_customer"} - {""}),
        "geography": [(_get(f, "value") or {}) | {"page": _get(f, "page")} for f in latest
                      if _get(f, "key") == "geography_revenue"],
        "government": [(_get(f, "value") or {}).get("text") for f in latest if _get(f, "key") == "government_share"],
        "export_share": next((m.value for m in out if m.metric == "export_share"), None),
    }
    return out, summary
