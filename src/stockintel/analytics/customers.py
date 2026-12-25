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


#: "55.01 (₹ In Crore)" and "7,567.22 (H in Crores)": the unit is in brackets after the number.
_UNIT_AFTER = re.compile(r"(\d[\d,.]*)\s*\([^)\d]*?\b(crores?|lakhs?|lacs?|millions?)\)", re.I)


def share_pct(value: dict[str, Any], revenue_cr: float | None) -> tuple[float | None, str]:
    """Share of revenue from ``share_text``; else ``amount_text`` / revenue.

    "More than 10%" is only the disclosure limit, so an amount is better when there is one."""
    p = parse_pct(value.get("share_text"))
    amts = parse_amounts(_UNIT_AFTER.sub(r"\1 \2", value.get("amount_text") or ""))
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


_JOINT = re.compile(r"\b(" + "|".join(_WORD_N) + r"|\d{1,2})\s+(?:(?:largest|external|major|single)\s+)*customers?\b", re.I)


_SEVERAL = re.compile(r"\bcombined\b|\bcustomers\b.{0,60}\b(?:individually|each|aggregate)|\baggregate\b.{0,60}\bcustomers\b",
                      re.I | re.S)


def joint_customers(value: dict[str, Any], quote: str | None) -> int | None:
    """How many customers one fact covers: "two largest customers combined" -> 2; None = several, number not told."""
    name = (value.get("name") or "").strip()
    if name and not re.search(r"combined", name, re.I):
        return 1
    texts = [t for t in (name, value.get("amount_text"), value.get("share_text"), quote) if t]
    for text in texts:
        n = parse_n(mt.group(1)) if (mt := _JOINT.search(text)) else None
        if n:
            return n
    return None if any(_SEVERAL.search(t) for t in texts) else 1


#: Words that show that a share is not a share of the revenue of the whole company.
_PART = re.compile(r"\bdivisions?\b|\bsegments?\b|\bbusiness\)|select products|order book|\bCDMO\b|"
                   r"\bof the \w+ sales\b|foreign exchange", re.I)
_HOME = re.compile(r"(?:with)?in india|india|domestic", re.I)
_ABROAD = re.compile(r"outside india|(?:total )?exports?|overseas|international|foreign", re.I)
_PART_YEAR = re.compile(r"\bQ[1-4]\b|\bH[12]\b|\bquarter|half[- ]year", re.I)


def _basis_of(f: Any) -> str | None:
    v = _get(f, "value") or {}
    text = f"{v.get('share_text') or ''} {_get(f, 'quote') or ''}"
    if v.get("basis"):
        return v["basis"]
    return "standalone" if re.search(r"stand-?\s?alone", text, re.I) else (
        "consolidated" if re.search(r"consolidated", text, re.I) else None)


def pick_export_share(
    facts: Sequence[Any], fd: FinData | None, fd_own: FinData | None = None
) -> tuple[float, date | None, dict[str, Any]] | None:
    """Best disclosed export share: full years before part years, the newest first, the group before the parent.

    A share of one division is not used. An amount is used only for a full year, and it is divided by the
    revenue of the same basis."""
    fy_ends = set(fd.fy_ends("revenue")) if fd is not None and not fd.empty else set()
    best = None
    for i, f in enumerate(facts):
        v, end, domestic = _get(f, "value") or {}, _get(f, "period_end"), False
        if _get(f, "key") == "geography_revenue":
            # one country is not all exports: use the row for all foreign sales, or 100 less the row for India
            region = (v.get("region") or "").strip()
            domestic = bool(_HOME.fullmatch(region))
            if not domestic and not _ABROAD.fullmatch(region):
                continue
        elif _get(f, "key") != "export_share":
            continue
        text = " ".join(str(x) for x in (v.get("share_text"), v.get("amount_text"), _get(f, "quote")) if x)
        if _PART.search(text):
            continue
        basis, full_year = _basis_of(f), end in fy_ends if fy_ends else bool(end and end.month == 3)
        s = parse_pct(v.get("share_text"))
        how = "disclosed share"
        if s is None:
            if not full_year or _PART_YEAR.search(v.get("amount_text") or ""):
                continue
            s, how = share_pct(v, _fy_revenue_cr(fd_own if basis == "standalone" else fd, end)[0])
        if s is None or not 0 <= s <= 100:
            continue
        s = 100 - s if domestic else s
        rank = (full_year, end or date.min, {"consolidated": 2, None: 1}.get(basis, 0),
                _get(f, "key") == "export_share", how == "disclosed share", -i)
        if best is None or rank > best[0]:
            best = (rank, s, end, {"source": how, "page": _get(f, "page"), "value_basis": basis})
    return best and best[1:]


def customer_concentration(
    facts: Sequence[Any], fd: FinData | None = None, period_end: date | None = None, fd_own: FinData | None = None
) -> tuple[float | None, dict[str, Any]]:
    """(value pct, meta) - see the module docstring for the formula."""
    rev_cr, fy = _fy_revenue_cr(fd, period_end)
    own_cr, _ = _fy_revenue_cr(fd_own, period_end)
    # an asset manager gets its fees from its own funds: the fund is not a customer that can leave
    majors = [f for f in facts if _get(f, "key") == "major_customer"
              and not re.search(r"\bmutual fund\b", (_get(f, "value") or {}).get("name") or "", re.I)]
    shares, parts, seen = [], [], {}
    for f in majors:
        v = _get(f, "value") or {}
        s, how = share_pct(v, own_cr if v.get("basis") == "standalone" else rev_cr)
        if s is not None and s >= 9.95:
            # the same customer is in the standalone and in the consolidated notes (two pages)
            who = ((v.get("name") or "").strip().lower(), round(s, 1))
            if seen.setdefault(who, _get(f, "page")) != _get(f, "page"):
                continue
            shares.append(s)
            parts.append({"name": v.get("name"), "count": joint_customers(v, _get(f, "quote")),
                          "share_pct": round(s, 2), "how": how, "page": _get(f, "page")})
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
    isin: str, facts: Sequence[Any], fd: FinData | None, *, today: date | None = None, fd_own: FinData | None = None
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
    value, meta = customer_concentration(conc, fd, conc_end, fd_own)
    reason = meta.pop("reason", None)
    out.append(metric(isin, "customer_concentration", value, conc_end, "FY", basis, "pct", reason,
                      formula="Ind AS 108 sum of customers >= 10%; else top-N share; else 0 if none >= 10%", **meta))
    counts = [c["count"] for c in meta.get("customers", [])]
    known = bool(counts) and None not in counts
    out.append(metric(isin, "major_customer_count", float(sum(counts)) if known else None, conc_end, "FY", basis, "count",
                      None if known else "number of customers not disclosed"))

    exp, exp_end, exp_meta = export_share_from_segments(fd)
    if exp is not None:
        out.append(metric(isin, "export_share", exp, exp_end, "FY", basis, "pct", source="xbrl segments", **exp_meta))
    else:
        cand = pick_export_share(facts, fd, fd_own)
        out.append(metric(isin, "export_share", cand[0] if cand else None, (cand and cand[1]) or pe, "FY", basis, "pct",
                          None if cand else "not disclosed", **(cand[2] if cand else {})))
    govs, _ = latest_facts([f for f in latest if not _PART.search(str(_get(f, "value") or {}))], ("government_share",))
    gov = next((p for f in govs if (p := parse_pct((_get(f, "value") or {}).get("share_text"))) is not None), None)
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
