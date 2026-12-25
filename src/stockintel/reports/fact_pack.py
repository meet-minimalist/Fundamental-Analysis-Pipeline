"""Fact pack: every number and fact of one company for a report, with sources (JSON).

Python builds the fact pack from the database; templates render numbers from it; the LLM may
write narrative only from it. ``build_fact_pack(session, isin, as_of)`` returns a plain dict
(JSON-serialisable). ``diff_fact_packs(old, new)`` lists what changed since the previous report.

Sources: every item that comes from a document or a web page carries ``"src": "S<n>"``; the
``sources`` list maps these ids to a URL and / or a document id + page.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from stockintel.analytics.splits import price_divisors
from stockintel.core import models as m
from stockintel.core.config import load_yaml
from stockintel.core.logging import get_logger

log = get_logger(__name__)

SCHEMA_VERSION = 1

VALUATION_METRICS = ("market_cap", "ev", "pe_ttm", "pb", "ev_ebitda", "earnings_yield", "fcf_yield",
                     "pe_vs_own_history", "ev_ebitda_vs_peers", "implied_growth", "implied_growth_gap")
GROWTH_METRICS = ("revenue_yoy_q", "revenue_yoy_ttm", "revenue_cagr_3y", "revenue_cagr_5y", "ebitda_yoy_ttm",
                  "ebitda_cagr_3y", "pat_yoy_q", "pat_yoy_ttm", "pat_cagr_3y", "eps_cagr_3y")
MANAGEMENT_METRICS = ("guidance_hit_rate", "transparency_score", "tone_consistency", "governance_score")
BUSINESS_METRICS = ("customer_concentration", "order_book_to_revenue", "market_share_listed_peers",
                    "market_share_change_4q")
# Capital-allocation metrics written by the business package (analytics.capital_allocation) + ratios.
CAPITAL_ALLOCATION_METRICS = ("capex_to_sales", "capex_to_cfo", "capex_to_cfo_3y", "capex_to_depreciation",
                              "incremental_roce", "dividend_payout", "employee_cost_to_revenue", "rnd_to_revenue",
                              "cash_deployed_cr")
CAPITAL_ALLOCATION_PREFIXES = ("capalloc_", "capital_allocation_")
BUSINESS_MODULES = ("business_profile", "segments", "supply_chain", "customers", "order_book", "mna", "capex",
                    "capital_allocation", "market_position")
MANAGEMENT_MODULES = ("management_tone", "transparency", "people", "director_profile", "remuneration")

QUARTER_ITEMS = ("revenue", "ebitda", "other_income", "finance_costs", "depreciation_amortisation",
                 "profit_before_tax", "pat", "eps_diluted")
QUARTER_ITEMS_FIN = ("revenue", "interest_earned", "finance_costs", "nii", "profit_before_tax", "pat", "eps_diluted")
YEAR_FLOW_ITEMS = ("revenue", "ebitda", "pat", "cash_from_operations", "capex", "fcf", "eps_diluted")
YEAR_BS_ITEMS = ("total_debt", "cash_like", "equity", "total_assets", "trade_receivables", "inventories")
IMPORTANT_TAGS = {"auditor_resignation", "independent_director_resignation", "kmp_change", "order_win", "acquisition",
                  "merger", "divestment", "open_offer", "capacity_expansion", "insolvency", "default", "fraud",
                  "regulatory_action", "litigation", "fund_raising", "buyback", "rating", "results_delay",
                  "earnings_call", "investor_presentation", "results"}


# --------------------------------------------------------------------------- helpers


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else round(f, 6)


def _iso(d: Any) -> str | None:
    if d is None:
        return None
    if isinstance(d, datetime):
        return d.date().isoformat()
    if isinstance(d, date):
        return d.isoformat()
    return str(d)


def jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple | set):
        return [jsonable(x) for x in v]
    if isinstance(v, datetime | date):
        return _iso(v)
    if isinstance(v, Decimal):
        return _num(v)
    if isinstance(v, float):
        return _num(v)
    return v


class Sources:
    """Collects sources and gives each a stable id S1, S2, ..."""

    def __init__(self, session: Session):
        self.session = session
        self.items: list[dict[str, Any]] = []
        self._keys: dict[tuple, str] = {}
        self._docs: dict[int, m.Document | None] = {}

    def doc(self, document_id: int) -> m.Document | None:
        if document_id not in self._docs:
            self._docs[document_id] = self.session.get(m.Document, document_id)
        return self._docs[document_id]

    def add(self, label: str, *, url: str | None = None, document_id: int | None = None, page: int | None = None,
            kind: str = "document") -> str | None:
        if not url and not document_id:
            return None
        if document_id and not url:
            d = self.doc(document_id)
            if d is not None:
                url = d.source_url
                label = label or (d.title or d.doc_type)
        key = (url or "", document_id or 0, page or 0)
        if key in self._keys:
            return self._keys[key]
        sid = f"S{len(self.items) + 1}"
        self._keys[key] = sid
        self.items.append({"id": sid, "kind": kind, "label": (label or "")[:240], "url": url,
                           "document_id": document_id, "page": page})
        return sid


# --------------------------------------------------------------------------- sections


def _company(c: m.Company) -> dict[str, Any]:
    return {
        "isin": c.isin, "name": c.name, "symbol": c.primary_symbol, "exchange": c.primary_exchange,
        "industry_macro": c.industry_macro, "sector": c.industry_sector, "industry": c.industry,
        "industry_basic": c.industry_basic, "size_category": c.size_category, "template": c.accounting_template,
        "tier": c.tier, "in_pilot": bool(c.in_pilot), "watchlist": bool(c.is_watchlist), "status": c.status,
        "shares_outstanding": c.shares_outstanding,
    }


def _price(session: Session, c: m.Company, as_of: date) -> dict[str, Any]:
    P = m.PriceDaily
    rows = session.execute(
        select(P.trade_date, P.close, P.exchange, P.traded_value, P.high, P.low, P.open)
        .where(P.company_id == c.id, P.trade_date <= as_of, P.trade_date >= as_of - timedelta(days=370),
               P.close.is_not(None)).order_by(P.trade_date)
    ).all()
    by_day: dict[date, Any] = {}
    for r in rows:
        if r.trade_date not in by_day or r.exchange == "NSE":
            by_day[r.trade_date] = r
    if not by_day:
        return {}
    days = sorted(by_day)
    last = by_day[days[-1]]
    year = [by_day[d] for d in days]
    tv = [r.traded_value for r in year[-63:] if r.traded_value]
    first = by_day[days[0]]
    div = price_divisors([(d, by_day[d].open, by_day[d].close) for d in days])
    first_close = first.close / div[days[0]]
    return {
        "close": _num(last.close), "date": _iso(last.trade_date), "exchange": last.exchange,
        "high_52w": _num(max((r.high or r.close) / div[r.trade_date] for r in year)),
        "low_52w": _num(min((r.low or r.close) / div[r.trade_date] for r in year)),
        "split_adjusted": div[days[0]] != 1.0,
        "avg_traded_value_3m": _num(sum(tv) / len(tv)) if tv else None,
        "change_pct_since_first": _num((last.close / first_close - 1) * 100) if first_close and len(days) > 1 else None,
        "first_date": _iso(days[0]), "days": len(days),
    }


def _metrics(session: Session, c: m.Company, as_of: date) -> dict[str, dict[str, Any]]:
    M = m.MetricValue
    out: dict[str, dict[str, Any]] = {}
    for r in session.execute(
        select(M).where(M.company_id == c.id, M.period_end <= as_of + timedelta(days=1)).order_by(M.period_end)
    ).scalars():
        meta = r.meta or {}
        entry = {
            "value": _num(r.value), "unit": meta.get("unit"), "period_end": _iso(r.period_end),
            "period_type": r.period_type, "basis": r.basis, "peer_percentile": _num(r.peer_percentile),
            "peer_level": meta.get("peer_level"), "peer_group": meta.get("peer_group"), "peer_n": meta.get("peer_n"),
        }
        if r.value is None:
            entry["reason"] = meta.get("reason")
        prev = out.get(r.metric)
        if prev is None or r.value is not None or prev.get("value") is None:
            out[r.metric] = entry  # latest with a value wins over an older one; a newer value wins always
    return out


def _metric_history(session: Session, c: m.Company, metric: str, n: int = 8) -> list[dict[str, Any]]:
    M = m.MetricValue
    rows = session.execute(select(M.period_end, M.value).where(M.company_id == c.id, M.metric == metric)
                           .order_by(M.period_end.desc()).limit(n)).all()
    return [{"period_end": _iso(d), "value": _num(v)} for d, v in reversed(rows)]


def _scores(session: Session, c: m.Company, as_of: date) -> dict[str, Any]:
    S = m.Score
    rows = session.execute(select(S).where(S.company_id == c.id, S.as_of <= as_of).order_by(S.as_of)).scalars().all()
    if not rows:
        return {}
    latest_date = rows[-1].as_of
    cur = {r.pillar: r for r in rows if r.as_of == latest_date}
    weights = {p: float(s.get("weight", 0)) for p, s in (load_yaml("scoring").get("pillars") or {}).items()}
    pillars = {}
    for p in weights:
        r = cur.get(p)
        comps = (r.components or {}) if r else {}
        pillars[p] = {"value": _num(r.value) if r else None, "weight": weights[p], "coverage": comps.get("coverage"),
                      "missing": comps.get("missing", []), "components": comps.get("components", {})}
    total = cur.get("total")
    history = [{"as_of": _iso(r.as_of), "value": _num(r.value)} for r in rows if r.pillar == "total"][-12:]
    return {"as_of": _iso(latest_date), "total": _num(total.value) if total else None,
            "total_coverage": (total.components or {}).get("coverage") if total else None,
            "pillars": pillars, "history": history}


def _financials(session: Session, c: m.Company, as_of: date) -> dict[str, Any]:
    from stockintel.analytics.fin_service import load_inputs
    from stockintel.analytics.timeseries import FinData, facts_to_frame

    facts = [f for f in load_inputs(session, c)["facts"] if f["period_end"] <= as_of]
    if not facts:
        return {}
    fd = FinData(facts_to_frame(facts), template=c.accounting_template or "corporate", fy_end_month=c.fy_end_month or 3)
    if fd.empty:
        return {}
    fin = (c.accounting_template or "corporate") in ("bank", "nbfc", "insurance")
    q_items = QUARTER_ITEMS_FIN if fin else QUARTER_ITEMS
    qends = fd.quarter_ends("revenue")[-8:]
    quarters = {"periods": [_iso(q) for q in qends], "rows": {}}
    for item in q_items:
        vals = [_num(fd.quarter(item, q).value) for q in qends]
        if any(v is not None for v in vals):
            quarters["rows"][item] = vals
    if not fin and "ebitda" in quarters["rows"] and "revenue" in quarters["rows"]:
        quarters["rows"]["ebitda_margin_pct"] = [
            _num(e / r * 100) if e is not None and r else None
            for e, r in zip(quarters["rows"]["ebitda"], quarters["rows"]["revenue"], strict=True)]
    fends = fd.fy_ends("revenue")[-5:]
    years = {"periods": [_iso(e) for e in fends], "rows": {}}
    for item in YEAR_FLOW_ITEMS:
        vals = [_num(fd.fy(item, e).value) for e in fends]
        if any(v is not None for v in vals):
            years["rows"][item] = vals
    for item in YEAR_BS_ITEMS:
        vals = [_num(fd.bs(item, e)) for e in fends]
        if any(v is not None for v in vals):
            years["rows"][item] = vals
    # latest segment revenue
    seg: dict[str, Any] = {}
    seg_keys = [k for k in fd.segments if k[0] in ("segment_revenue", "segment_revenue_from_operations")]
    if seg_keys:
        latest = max(seg_keys, key=lambda k: (k[2], k[1] == "Q"))
        seg = {"period_end": _iso(latest[2]), "period_type": latest[1],
               "revenue": {k: _num(v) for k, v in sorted(fd.segments[latest].items(), key=lambda kv: -kv[1])}}
    return {"basis": fd.basis, "unit": "INR", "quarters": quarters, "years": years, "segments": seg}


def _flags(session: Session, c: m.Company, srcs: Sources) -> dict[str, Any]:
    F = m.Flag
    out: dict[str, list] = {"open": [], "closed_recent": []}
    for f in session.execute(select(F).where(F.company_id == c.id).order_by(F.first_seen.desc())).scalars():
        ev = f.evidence or {}
        refs = []
        for s in ev.get("sources") or []:
            sid = srcs.add(s.get("label", f.title), url=s.get("url"), document_id=s.get("document_id"),
                           page=s.get("page"), kind="flag_evidence")
            if sid:
                refs.append(sid)
        item = {"rule_id": f.rule_id, "severity": f.severity, "title": f.title, "summary": ev.get("summary"),
                "values": ev.get("values", {}), "dates": ev.get("dates", []), "first_seen": _iso(f.first_seen),
                "last_seen": _iso(f.last_seen), "status": f.status, "src": refs}
        if f.status == "open":
            out["open"].append(item)
        elif len(out["closed_recent"]) < 10:
            out["closed_recent"].append(item)
    sev_order = {"exclude": 0, "warning": 1, "info": 2}
    out["open"].sort(key=lambda x: (sev_order.get(x["severity"], 3), x["rule_id"]))
    out["counts"] = {s: sum(1 for x in out["open"] if x["severity"] == s) for s in ("exclude", "warning", "info")}
    return out


def _ratings(session: Session, c: m.Company, srcs: Sources) -> list[dict[str, Any]]:
    R = m.RatingAction
    out = []
    for r in session.execute(select(R).where(R.company_id == c.id).order_by(R.action_date.desc(), R.id.desc())
                             .limit(25)).scalars():
        out.append({"agency": r.agency, "instrument": (r.instrument or "")[:120], "amount_cr": _num(r.amount_cr),
                    "rating": r.rating, "outlook": r.outlook, "watch": r.watch, "action": r.action,
                    "date": _iso(r.action_date), "issuer_not_cooperating": r.issuer_not_cooperating,
                    "src": srcs.add(f"{r.agency} rating rationale {r.action_date}", url=r.rationale_url,
                                    document_id=r.document_id, kind="rating")})
    return out


def _regulatory(session: Session, c: m.Company, as_of: date, srcs: Sources) -> dict[str, Any]:
    A, S = m.RegulatoryAction, m.SurveillanceStatus
    acts = []
    for r in session.execute(select(A).where(A.company_id == c.id, A.match_status != "rejected")
                             .order_by(A.order_date.desc().nulls_last()).limit(30)).scalars():
        acts.append({"regulator": r.regulator, "type": r.action_type, "title": r.title[:240],
                     "date": _iso(r.order_date), "amount_inr": _num(r.amount), "match_status": r.match_status,
                     "src": srcs.add(f"{r.regulator} {r.action_type}", url=r.url, document_id=r.document_id,
                                     kind="regulatory")})
    latest = dict(session.execute(select(S.exchange, S.as_of).order_by(S.as_of)).all())
    surv = [{"exchange": s.exchange, "measure": s.measure, "stage": s.stage, "as_of": _iso(s.as_of),
             "start_date": _iso(s.start_date)}
            for s in session.execute(select(S).where(S.company_id == c.id)).scalars()
            if latest.get(s.exchange) == s.as_of]
    fines = [a for a in acts if a["type"] in ("fine", "penalty")]
    return {"actions": acts, "surveillance": surv,
            "fines_total_inr": _num(sum(a["amount_inr"] or 0 for a in fines)) if fines else None,
            "fines_count": len(fines)}


def _ownership(session: Session, c: m.Company, as_of: date) -> dict[str, Any]:
    S, P = m.Shareholding, m.PledgeSnapshot
    by_q: dict[date, dict[str, Any]] = defaultdict(dict)
    for r in session.execute(select(S).where(S.company_id == c.id, S.period_end <= as_of)).scalars():
        by_q[r.period_end][r.category] = _num(r.pct)
    pledges = {p.as_of: p for p in session.execute(select(P).where(P.company_id == c.id)).scalars()}
    quarters = []
    for q in sorted(by_q)[-8:]:
        row = {"period_end": _iso(q), **{k: by_q[q].get(k) for k in ("promoter", "fii", "dii", "mutual_funds",
                                                                      "insurance", "public", "government")}}
        p = pledges.get(q)
        row["pledged_pct_of_promoter"] = _num(p.pledged_pct_of_promoter) if p else None
        quarters.append(row)
    T = m.InsiderTrade
    trades = [{"person": t.person_name, "category": t.person_category, "type": t.txn_type, "shares": t.shares,
               "value_inr": _num(t.value), "date": _iso(t.txn_date_to or t.disclosed_on), "mode": t.mode}
              for t in session.execute(select(T).where(T.company_id == c.id)
                                       .order_by(T.disclosed_on.desc().nulls_last()).limit(10)).scalars()]
    D = m.MarketDeal
    deals = [{"date": _iso(d.deal_date), "type": d.deal_type, "client": d.client_name, "side": d.side,
              "quantity": d.quantity, "price": _num(d.price)}
             for d in session.execute(select(D).where(D.company_id == c.id).order_by(D.deal_date.desc())
                                      .limit(10)).scalars()]
    return {"quarters": quarters, "insider_trades": trades, "deals": deals}


def _facts(session: Session, c: m.Company, modules: tuple[str, ...], srcs: Sources, limit: int = 25
           ) -> dict[str, list[dict[str, Any]]]:
    E = m.ExtractedFact
    out: dict[str, list[dict[str, Any]]] = {}
    rows = session.execute(
        select(E).where(E.company_id == c.id, E.module.in_(modules), E.validated.is_(True))
        .order_by(E.module, E.period_end.desc().nulls_last(), E.confidence.desc().nulls_last())
    ).scalars().all()
    for f in rows:
        bucket = out.setdefault(f.module, [])
        if len(bucket) >= limit:
            continue
        bucket.append({"key": f.key, "value": jsonable(f.value or {}), "period_end": _iso(f.period_end),
                       "quote": (f.quote or "")[:400], "page": f.page, "confidence": _num(f.confidence),
                       "src": srcs.add(f"{f.module}: {f.key}", document_id=f.document_id, page=f.page, kind="fact")})
    return out


def _management(session: Session, c: m.Company, metrics: dict[str, Any], srcs: Sources) -> dict[str, Any]:
    G = m.Guidance
    ledger = []
    for g in session.execute(select(G).where(G.company_id == c.id)
                             .order_by(G.made_on.desc().nulls_last()).limit(30)).scalars():
        ledger.append({"made_on": _iso(g.made_on), "speaker": g.speaker, "metric": g.metric, "target": g.target_text,
                       "target_low": _num(g.target_low), "target_high": _num(g.target_high), "unit": g.unit,
                       "due": _iso(g.due_period_end), "status": g.status, "resolved_on": _iso(g.resolved_on),
                       "quote": (g.quote or "")[:300],
                       "src": srcs.add(f"guidance: {g.metric}", document_id=g.made_in_document_id, page=g.page,
                                       kind="guidance")})
    counts: dict[str, int] = defaultdict(int)
    for g in ledger:
        counts[g["status"]] += 1
    CR, PE = m.CompanyRole, m.Person
    people = []
    for r, p in session.execute(select(CR, PE).join(PE, PE.id == CR.person_id).where(CR.company_id == c.id)
                                .order_by(CR.end_date.is_not(None), CR.role)).all():
        prof = p.profile or {}
        if re.search(r"\bcommittee\b|\bnil\b", p.name or "", re.I):
            continue  # a table heading, not a person
        people.append({"name": p.name, "din": p.din, "role": r.role, "category": r.category,
                       "start": _iso(r.start_date), "end": _iso(r.end_date), "end_reason": r.end_reason,
                       "qualifications": prof.get("qualifications"), "experience": prof.get("experience"),
                       "other_directorships": prof.get("other_directorships"),
                       "src": srcs.add(f"role {r.role}: {p.name}", url=(r.meta or {}).get("source_url"),
                                       document_id=r.source_document_id, kind="people")})
    return {"metrics": {k: metrics[k] for k in MANAGEMENT_METRICS if k in metrics},
            "guidance": ledger, "guidance_counts": dict(counts),
            "facts": _facts(session, c, MANAGEMENT_MODULES, srcs), "people": people}


def _business(session: Session, c: m.Company, metrics: dict[str, Any], srcs: Sources) -> dict[str, Any]:
    cap = {k: v for k, v in metrics.items()
           if k in CAPITAL_ALLOCATION_METRICS or k.startswith(CAPITAL_ALLOCATION_PREFIXES)}
    return {"metrics": {k: metrics[k] for k in BUSINESS_METRICS if k in metrics}, "capital_allocation_metrics": cap,
            "facts": _facts(session, c, BUSINESS_MODULES, srcs)}


def _events(session: Session, c: m.Company, as_of: date, srcs: Sources, days: int = 120) -> list[dict[str, Any]]:
    from stockintel.markets.india.announcement_rules import classify_announcement

    A = m.Announcement
    since = datetime.combine(as_of - timedelta(days=days), datetime.min.time(), UTC)
    out, seen = [], set()
    for a in session.execute(select(A).where(A.company_id == c.id, A.announced_at >= since)
                             .order_by(A.announced_at.desc())).scalars():
        tags = set(a.classified_tags or []) or set(classify_announcement(a)[2])
        important = sorted(tags & IMPORTANT_TAGS)
        if not important:
            continue
        key = (a.announced_at.date(), tuple(important))
        if key in seen:
            continue
        seen.add(key)
        out.append({"date": _iso(a.announced_at), "subject": (a.subject or a.category or "")[:200], "tags": important,
                    "src": srcs.add(f"{a.exchange} announcement {a.announced_at.date()}", url=a.attachment_url,
                                    document_id=a.document_id, kind="announcement")})
        if len(out) >= 25:
            break
    return out


def _news(session: Session, c: m.Company, as_of: date, srcs: Sources) -> list[dict[str, Any]]:
    N = m.NewsItem
    rows = session.execute(select(N).where(N.company_id == c.id).order_by(N.published_at.desc().nulls_last())
                           .limit(10)).scalars()
    return [{"date": _iso(n.published_at), "title": n.title[:200], "source": n.source, "event_type": n.event_type,
             "src": srcs.add(n.title[:120], url=n.url, kind="news")} for n in rows]


def _third_party(session: Session, c: m.Company, srcs: Sources) -> list[dict[str, Any]]:
    T = m.ThirdPartyReport
    rows = session.execute(select(T).where(T.company_id == c.id).order_by(T.published_on.desc().nulls_last())
                           .limit(15)).scalars()
    return [{"publisher": t.publisher, "type": t.report_type, "title": t.title[:200], "published_on": _iso(t.published_on),
             "rating": t.rating, "target_price": _num(t.target_price), "summary": (t.summary or "")[:600],
             "src": srcs.add(f"{t.publisher or 'third party'}: {t.title[:100]}", url=t.url, kind="third_party")}
            for t in rows]


def _financial_sources(session: Session, c: m.Company, srcs: Sources) -> list[str]:
    """XBRL / results documents behind the financial tables (latest 6)."""
    F = m.FinancialFact
    ids = [d for (d,) in session.execute(
        select(F.source_document_id).where(F.company_id == c.id, F.source_document_id.is_not(None))
        .group_by(F.source_document_id).order_by(F.source_document_id.desc()).limit(6))]
    urls = []
    if not ids:
        seen = set()
        for (meta,) in session.execute(select(F.meta).where(F.company_id == c.id).limit(4000)):
            u = (meta or {}).get("source_url")
            if u and u not in seen:
                seen.add(u)
                urls.append(u)
    refs = [srcs.add("XBRL financial results", document_id=d, kind="financials") for d in ids]
    refs += [srcs.add("XBRL financial results", url=u, kind="financials") for u in urls[:6]]
    return [r for r in refs if r]


# --------------------------------------------------------------------------- build + diff


def build_fact_pack(session: Session, isin: str, as_of: date, previous: dict[str, Any] | None = None
                    ) -> dict[str, Any]:
    """Fact pack of one company. ``previous`` (an older fact pack) feeds the "what changed" list."""
    c = session.scalar(select(m.Company).where(m.Company.isin == isin))
    if c is None:
        raise KeyError(f"Unknown ISIN {isin}")
    srcs = Sources(session)
    gaps: list[str] = []
    pack: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "as_of": as_of.isoformat(),
                            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"), "company": _company(c)}

    def part(name: str, fn, default):
        try:
            return fn()
        except Exception as exc:  # a broken part must not stop the report
            log.exception("fact pack part %s failed for %s", name, isin)
            gaps.append(f"{name}: error {type(exc).__name__}")
            return default

    metrics = part("metrics", lambda: _metrics(session, c, as_of), {})
    pack["price"] = part("price", lambda: _price(session, c, as_of), {})
    pack["valuation"] = {k: metrics[k] for k in VALUATION_METRICS if k in metrics}
    pack["scores"] = part("scores", lambda: _scores(session, c, as_of), {})
    pack["metrics"] = {k: v for k, v in metrics.items() if not k.startswith("seg_rev_yoy:")}
    pack["growth"] = {k: metrics[k] for k in GROWTH_METRICS if k in metrics}
    pack["financials"] = part("financials", lambda: _financials(session, c, as_of), {})
    pack["financials_src"] = part("financial sources", lambda: _financial_sources(session, c, srcs), [])
    pack["flags"] = part("flags", lambda: _flags(session, c, srcs), {"open": [], "closed_recent": [], "counts": {}})
    pack["ratings"] = part("ratings", lambda: _ratings(session, c, srcs), [])
    pack["regulatory"] = part("regulatory", lambda: _regulatory(session, c, as_of, srcs), {})
    pack["ownership"] = part("ownership", lambda: _ownership(session, c, as_of), {})
    pack["management"] = part("management", lambda: _management(session, c, metrics, srcs), {})
    pack["business"] = part("business", lambda: _business(session, c, metrics, srcs), {})
    pack["audit"] = part("audit", lambda: _facts(session, c, ("audit",), srcs).get("audit", []), [])
    pack["events"] = part("events", lambda: _events(session, c, as_of, srcs), [])
    pack["news"] = part("news", lambda: _news(session, c, as_of, srcs), [])
    pack["third_party"] = part("third party", lambda: _third_party(session, c, srcs), [])
    pack["pe_history"] = part("pe history", lambda: _metric_history(session, c, "pe_ttm"), [])

    if not pack["financials"]:
        gaps.append("no financial statements (XBRL) yet")
    if not pack["scores"]:
        gaps.append("no scores yet")
    if not pack["price"]:
        gaps.append("no prices")
    mg = pack["management"] or {}
    if not mg.get("guidance"):
        gaps.append("no guidance ledger (transcripts not processed)")
    if not (pack["business"] or {}).get("facts"):
        gaps.append("no business-module facts (annual report not processed)")
    if not pack["audit"]:
        gaps.append("no audit facts (annual report not processed)")
    if not pack["third_party"]:
        gaps.append("no third-party reports found")
    pack["data_gaps"] = gaps
    pack["sources"] = srcs.items
    pack["changes"] = diff_fact_packs(previous, pack) if previous else []
    pack["previous_as_of"] = previous.get("as_of") if previous else None
    return jsonable(pack)


def _changed(a: float | None, b: float | None, rel: float = 0.005, abs_tol: float = 1e-9) -> bool:
    if a is None or b is None:
        return a is not b
    return abs(a - b) > max(abs_tol, rel * max(abs(a), abs(b)))


KEY_DIFF_METRICS = ("pe_ttm", "ev_ebitda", "pb", "revenue_yoy_ttm", "pat_yoy_ttm", "ebitda_margin_ttm", "roe",
                    "roce", "debt_to_equity", "promoter_holding", "pledge_pct", "piotroski_f", "beneish_m")


def diff_fact_packs(old: dict[str, Any] | None, new: dict[str, Any]) -> list[dict[str, Any]]:
    """What changed between two fact packs (score, pillars, flags, ratings, key metrics, price, third party)."""
    if not old:
        return []
    out: list[dict[str, Any]] = []
    os_, ns = old.get("scores") or {}, new.get("scores") or {}
    if _changed(os_.get("total"), ns.get("total"), rel=0.0, abs_tol=0.5):
        out.append({"kind": "score", "item": "total", "from": os_.get("total"), "to": ns.get("total")})
    for p, v in (ns.get("pillars") or {}).items():
        ov = ((os_.get("pillars") or {}).get(p) or {}).get("value")
        if _changed(ov, v.get("value"), rel=0.0, abs_tol=2.0):
            out.append({"kind": "pillar", "item": p, "from": ov, "to": v.get("value")})
    old_open = {f["rule_id"]: f for f in (old.get("flags") or {}).get("open", [])}
    new_open = {f["rule_id"]: f for f in (new.get("flags") or {}).get("open", [])}
    for rid in sorted(set(new_open) - set(old_open)):
        out.append({"kind": "flag_opened", "item": rid, "severity": new_open[rid]["severity"],
                    "title": new_open[rid]["title"]})
    for rid in sorted(set(old_open) - set(new_open)):
        out.append({"kind": "flag_closed", "item": rid, "title": old_open[rid]["title"]})
    old_rk = {(r["agency"], r["date"], r["rating"]) for r in old.get("ratings") or []}
    for r in new.get("ratings") or []:
        if (r["agency"], r["date"], r["rating"]) not in old_rk and (r["date"] or "") > (old.get("as_of") or ""):
            out.append({"kind": "rating", "item": r["agency"], "to": r["rating"], "action": r["action"],
                        "date": r["date"]})
    om, nm = old.get("metrics") or {}, new.get("metrics") or {}
    for k in KEY_DIFF_METRICS:
        a, b = (om.get(k) or {}).get("value"), (nm.get(k) or {}).get("value")
        if a is not None and b is not None and _changed(a, b, rel=0.05):
            out.append({"kind": "metric", "item": k, "from": a, "to": b})
    op, np_ = (old.get("price") or {}).get("close"), (new.get("price") or {}).get("close")
    if op and np_ and _changed(op, np_, rel=0.0):
        out.append({"kind": "price", "item": "close", "from": op, "to": np_,
                    "change_pct": round((np_ / op - 1) * 100, 2)})
    old_tp = {t["title"] for t in old.get("third_party") or []}
    for t in new.get("third_party") or []:
        if t["title"] not in old_tp:
            out.append({"kind": "third_party", "item": t.get("publisher") or "", "title": t["title"]})
    return out


def load_previous_pack(session: Session, isin: str, as_of: date) -> dict[str, Any] | None:
    """Fact pack of the latest earlier company report (report row, else files in the reports folder)."""
    R, C = m.Report, m.Company
    row = session.execute(
        select(R.fact_pack_path).join(C, C.id == R.company_id)
        .where(C.isin == isin, R.kind == "company", R.as_of < as_of, R.fact_pack_path.is_not(None))
        .order_by(R.as_of.desc()).limit(1)).scalar()
    paths = [Path(row)] if row else []
    if not paths:
        from stockintel.core.storage import Storage

        folder = Storage().reports_dir / isin
        if folder.exists():
            paths = sorted((p for p in folder.glob("*.facts.json") if p.name[:10] < as_of.isoformat()), reverse=True)
    for p in paths:
        try:
            return json.loads(Path(p).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None
