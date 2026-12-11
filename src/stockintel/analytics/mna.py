"""M&A (module 8): deals, value vs market cap, later check of the acquired business.

Sources:

* Reg 30 announcements with the tags ``acquisition``, ``merger``, ``divestment``, ``open_offer``
  (rules of ``markets/india/announcement_rules.py`` applied again when the tags are empty). Value,
  stake and counterparty are parsed from the subject / body in code.
* Validated facts of module ``mna`` (``extract/mna.py``) and ``reg30`` facts with deal keys
  (``acquisition``, ``merger_amalgamation``, ``divestment``, ``joint_venture``).

Deals with the same type and counterparty (fuzzy match) within 120 days are one deal.

Metrics (period type D, period_end = the run date):

* ``mna_deal_count_3y``       number of deals in the last 3 years
* ``mna_value_to_mcap_3y``    sum of stated deal values of the last 3 years / current market cap, pct
                              (``meta.deals_without_value`` counts deals without a stated value)

Later check: when a counterparty name matches an XBRL segment name (fuzzy >= 80), the summary shows
that segment's revenue in the fiscal year of the deal and in the latest fiscal year.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from rapidfuzz import fuzz

from stockintel.analytics.customers import parse_pct
from stockintel.analytics.order_book import CRORE, Amount, parse_amounts
from stockintel.analytics.timeseries import FinData, metric
from stockintel.core.contracts import MetricRecord
from stockintel.core.periods import add_months, fiscal_year, fiscal_year_end

DEAL_TAGS = ("acquisition", "merger", "divestment", "open_offer")
FACT_KEYS = {"acquisition": "acquisition", "merger": "merger", "merger_amalgamation": "merger", "demerger": "merger",
             "divestment": "divestment", "joint_venture": "joint_venture", "open_offer": "open_offer"}
_COUNTERPARTY = re.compile(
    r"(?:acqui\w+|purchase|merger|amalgamation|divest\w*|sale|stake)\s+(?:of|in|with)\s+(?:\d+(?:\.\d+)?%\s+"
    r"(?:stake|equity|shares)\s+(?:of|in)\s+)?(?:[Mm]/[Ss]\.?\s*)?(?P<name>[A-Z][\w&.,'\- ]{2,80}?"
    r"(?:Limited|Ltd\.?|Private Limited|Pvt\.? Ltd\.?|LLP|Inc\.?|GmbH|B\.V\.|S\.A\.|Corporation|Company))",
)

_STAKE = re.compile(r"\d{1,3}(?:\.\d+)?\s*%\s*(?:stake|equity|shareholding|of (?:the )?(?:paid|share|equity))", re.I)


@dataclass
class Deal:
    deal_type: str
    on: date
    counterparty: str | None = None
    amount: Amount | None = None
    stake_pct: float | None = None
    rationale: str | None = None
    status: str | None = None
    sources: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"type": self.deal_type, "date": self.on.isoformat(), "counterparty": self.counterparty,
                "value_cr": round(self.amount.value_cr, 2) if self.amount else None,
                "value_text": self.amount.text if self.amount else None, "stake_pct": self.stake_pct,
                "rationale": self.rationale, "status": self.status, "sources": self.sources}


def _g(f: Any, k: str) -> Any:
    return f.get(k) if isinstance(f, dict) else getattr(f, k, None)


def parse_counterparty(text: str | None) -> str | None:
    if not text:
        return None
    m = _COUNTERPARTY.search(text)
    return m.group("name").strip(" ,.") if m else None


def deals_from_announcements(rows: Sequence[Any]) -> list[Deal]:
    from stockintel.markets.india.announcement_rules import classify_announcement

    out = []
    for r in rows:
        tags = list(_g(r, "classified_tags") or [])
        if not tags:
            _t, _c, tags = classify_announcement({"category": _g(r, "category"), "subcategory": _g(r, "subcategory"),
                                                  "subject": _g(r, "subject"), "body": _g(r, "body")})
        kind = next((t for t in DEAL_TAGS if t in tags), None)
        if kind is None:
            continue
        text = f"{_g(r, 'subject') or ''} {_g(r, 'body') or ''}"
        at = _g(r, "announced_at")
        amts = [a for a in parse_amounts(text) if a.value_cr >= 0.1]
        stake = _STAKE.search(text)
        out.append(Deal(kind, at.date() if isinstance(at, datetime) else at, parse_counterparty(text),
                        amts[0] if amts else None, parse_pct(stake.group(0)) if stake else None,
                        sources=[{"announcement": _g(r, "exchange_ref"), "subject": (_g(r, "subject") or "")[:200]}]))
    return out


def deals_from_facts(facts: Sequence[Any]) -> list[Deal]:
    out = []
    for f in facts:
        kind = FACT_KEYS.get(_g(f, "key") or "")
        if kind is None or _g(f, "module") not in (None, "mna", "reg30"):
            continue
        v = _g(f, "value") or {}
        amts = parse_amounts(v.get("value_text"))
        on = _g(f, "period_end") or date.today()
        out.append(Deal(kind, on, v.get("counterparty"), amts[0] if amts else None, parse_pct(v.get("stake_text")),
                        v.get("rationale") or v.get("summary"), v.get("status"),
                        [{"document_id": _g(f, "document_id"), "page": _g(f, "page"), "quote": _g(f, "quote")}]))
    return out


def merge_deals(deals: Sequence[Deal]) -> list[Deal]:
    merged: list[Deal] = []
    for d in sorted(deals, key=lambda x: x.on):
        same = next((m for m in merged if m.deal_type == d.deal_type and abs((m.on - d.on).days) <= 120 and (
            not m.counterparty or not d.counterparty or fuzz.token_set_ratio(m.counterparty, d.counterparty) >= 80)),
            None)
        if same is None:
            merged.append(d)
            continue
        same.counterparty = same.counterparty or d.counterparty
        same.amount = same.amount or d.amount
        same.stake_pct = same.stake_pct if same.stake_pct is not None else d.stake_pct
        same.rationale = same.rationale or d.rationale
        same.status = d.status or same.status
        same.sources += d.sources
    return merged


def later_check(deal: Deal, fd: FinData | None) -> dict[str, Any] | None:
    """Revenue of the XBRL segment whose name matches the counterparty: deal year vs latest year."""
    if fd is None or not deal.counterparty:
        return None
    names = {dim for (item, pt, _e), dims in fd.segments.items() if pt == "FY" for dim in dims}
    best = max(names, key=lambda n: fuzz.token_set_ratio(n, deal.counterparty), default=None)
    if not best or fuzz.token_set_ratio(best, deal.counterparty) < 80:
        return None
    fy_deal = fiscal_year_end(fiscal_year(deal.on, fd.fy_end_month), fd.fy_end_month)
    vals = {e: dims[best] for (item, pt, e), dims in fd.segments.items()
            if pt == "FY" and item == "segment_revenue" and best in dims}
    if not vals:
        return None
    latest = max(vals)
    base = vals.get(fy_deal)
    return {"segment": best, "fy_deal": fy_deal.isoformat(), "revenue_deal_fy_cr": round(base / CRORE, 2) if base else None,
            "fy_latest": latest.isoformat(), "revenue_latest_cr": round(vals[latest] / CRORE, 2),
            "growth_pct": round((vals[latest] - base) / abs(base) * 100.0, 2) if base and latest > fy_deal else None}


def compute_mna(
    isin: str, *, announcements: Sequence[Any] = (), facts: Sequence[Any] = (), fd: FinData | None = None,
    market_cap: float | None = None, today: date | None = None, basis: str = "consolidated",
) -> tuple[list[MetricRecord], dict[str, Any]]:
    today = today or date.today()
    deals = merge_deals(deals_from_announcements(announcements) + deals_from_facts(facts))
    since = add_months(today, -36)
    recent = [d for d in deals if d.on >= since and d.deal_type != "joint_venture"]
    with_value = [d for d in recent if d.amount is not None and d.deal_type in ("acquisition", "merger", "open_offer")]
    value_cr = sum(d.amount.value_cr for d in with_value)
    out = [metric(isin, "mna_deal_count_3y", float(len(recent)), today, "D", basis, "count",
                  acquisitions=sum(d.deal_type == "acquisition" for d in recent),
                  divestments=sum(d.deal_type == "divestment" for d in recent))]
    if not market_cap:
        ratio, reason = None, "market cap missing"
    elif not recent:
        ratio, reason = 0.0, None
    elif not with_value:
        ratio, reason = None, "no deal with a stated value"
    else:
        ratio, reason = value_cr * CRORE / market_cap * 100.0, None
    out.append(metric(isin, "mna_value_to_mcap_3y", ratio, today, "D", basis, "pct", reason,
                      deals_value_cr=round(value_cr, 2), deals_without_value=len(recent) - len(with_value),
                      market_cap_cr=round(market_cap / CRORE, 2) if market_cap else None))
    summary = {"deals": [], "deal_count_3y": len(recent), "value_3y_cr": round(value_cr, 2)}
    for d in deals:
        row = d.as_dict()
        if d.amount and market_cap:
            row["value_to_mcap_pct"] = round(d.amount.value_cr * CRORE / market_cap * 100.0, 2)
        chk = later_check(d, fd)
        if chk:
            row["later_check"] = chk
        summary["deals"].append(row)
    return out, summary
