"""Compute financial metrics for companies from the database and save them.

Reads (read-only) ``company``, ``financial_fact``, ``price_daily``, ``shareholding`` and
``pledge_snapshot``; writes ``metric_value`` through ``repository.save_metrics``.

* ``compute_metrics(isin)``  - growth, ratios, forensic, valuation, ownership for one company
* ``compute_all(isins)``     - all companies, then industry peer percentiles for every metric
* ``coverage(records)``      - metric -> number of companies with a value (for reports)
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from stockintel.analytics.forensic import compute_forensic
from stockintel.analytics.growth import compute_growth
from stockintel.analytics.ownership import compute_ownership
from stockintel.analytics.peers import peer_percentiles
from stockintel.analytics.ratios import compute_ratios
from stockintel.analytics.timeseries import FinData, facts_to_frame
from stockintel.analytics.valuation import compute_valuation
from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.contracts import MetricRecord, PledgeRecord, ShareholdingRecord
from stockintel.core.db import session_scope
from stockintel.core.logging import get_logger

log = get_logger(__name__)

_GROWTH_FOR_GAP = ("pat_cagr_3y", "pat_yoy_ttm", "revenue_yoy_ttm")


def _company(session: Session, isin: str) -> m.Company | None:
    return session.scalar(select(m.Company).where(m.Company.isin == isin))


def load_inputs(session: Session, company: m.Company) -> dict[str, Any]:
    facts = session.execute(
        select(m.FinancialFact.period_end, m.FinancialFact.period_type, m.FinancialFact.basis,
               m.FinancialFact.statement, m.FinancialFact.line_item, m.FinancialFact.dimension,
               m.FinancialFact.value, m.FinancialFact.unit).where(m.FinancialFact.company_id == company.id)
    ).mappings().all()
    prices = session.execute(
        select(m.PriceDaily.trade_date, m.PriceDaily.close, m.PriceDaily.exchange)
        .where(m.PriceDaily.company_id == company.id, m.PriceDaily.close.is_not(None))
        .order_by(m.PriceDaily.trade_date)
    ).all()
    holdings = [
        ShareholdingRecord(isin=company.isin, period_end=r.period_end, category=r.category, pct=r.pct,
                           shares=r.shares, holders=r.holders, pledged_pct=r.pledged_pct)
        for r in session.scalars(select(m.Shareholding).where(m.Shareholding.company_id == company.id))
    ]
    pledges = [
        PledgeRecord(isin=company.isin, as_of=r.as_of, promoter_holding_pct=r.promoter_holding_pct,
                     pledged_pct_of_promoter=r.pledged_pct_of_promoter, pledged_pct_of_total=r.pledged_pct_of_total,
                     source=r.source)
        for r in session.scalars(select(m.PledgeSnapshot).where(m.PledgeSnapshot.company_id == company.id))
    ]
    # one close per day, NSE preferred
    by_day: dict[date, float] = {}
    for d, close, exch in prices:
        if d not in by_day or exch == "NSE":
            by_day[d] = close
    return {"facts": [dict(r) for r in facts], "prices": sorted(by_day.items()), "holdings": holdings, "pledges": pledges}


def metrics_from_inputs(
    isin: str,
    facts: Sequence[dict[str, Any]],
    *,
    template: str = "corporate",
    prices: Sequence[tuple[date, float]] = (),
    holdings: Sequence[ShareholdingRecord] = (),
    pledges: Sequence[PledgeRecord] = (),
    shares_outstanding: float | None = None,
    fy_end_month: int = 3,
) -> list[MetricRecord]:
    """All metrics for one company from plain inputs (no database)."""
    out: list[MetricRecord] = []
    if facts:
        fd = FinData(facts_to_frame(facts), template=template, fy_end_month=fy_end_month)
        if not fd.empty:
            growth = compute_growth(fd, isin)
            out += growth
            out += compute_ratios(fd, isin)
            out += compute_forensic(fd, isin)
            gmap = {r.metric: r.value for r in growth}
            actual = next(((gmap[k], k) for k in _GROWTH_FOR_GAP if gmap.get(k) is not None), (None, ""))
            shares = shares_outstanding
            if shares is None:
                totals = sorted((h.period_end, h.shares) for h in holdings if h.category == "total" and h.shares)
                shares = float(totals[-1][1]) if totals else None
            price, pdate = (prices[-1][1], prices[-1][0]) if prices else (None, None)
            out += compute_valuation(fd, isin, price, pdate, shares, prices, actual)
    out += compute_ownership(isin, holdings, pledges)
    # one record per unique key
    uniq: dict[tuple, MetricRecord] = {}
    for r in out:
        uniq[(r.period_end, r.period_type, r.basis, r.metric)] = r
    return list(uniq.values())


def compute_metrics(isin: str, *, session: Session | None = None, save: bool = True) -> list[MetricRecord]:
    """Compute and (by default) save all metrics of one company."""
    if session is None:
        with session_scope() as s:
            return compute_metrics(isin, session=s, save=save)
    company = _company(session, isin)
    if company is None:
        log.warning("Unknown ISIN %s", isin)
        return []
    inp = load_inputs(session, company)
    records = metrics_from_inputs(
        isin, inp["facts"], template=company.accounting_template or "corporate", prices=inp["prices"],
        holdings=inp["holdings"], pledges=inp["pledges"],
        shares_outstanding=float(company.shares_outstanding) if company.shares_outstanding else None,
        fy_end_month=company.fy_end_month or 3,
    )
    if save and records:
        repo.save_metrics(session, records)
    return records


def apply_peer_percentiles(session: Session, records: Sequence[MetricRecord], save: bool = True) -> list[MetricRecord]:
    """Set ``peer_percentile`` on the latest value of each metric per company, within industry groups."""
    groups = {
        isin: {"industry_basic": ib, "industry": ind, "industry_sector": sec}
        for isin, ib, ind, sec in session.execute(
            select(m.Company.isin, m.Company.industry_basic, m.Company.industry, m.Company.industry_sector))
    }
    latest: dict[tuple[str, str], MetricRecord] = {}
    for r in records:
        key = (r.isin, r.metric)
        if r.metric.startswith("seg_rev_yoy:"):
            continue
        if key not in latest or r.period_end > latest[key].period_end:
            latest[key] = r
    by_metric: dict[str, dict[str, MetricRecord]] = defaultdict(dict)
    for (isin, metric_name), r in latest.items():
        by_metric[metric_name][isin] = r
    updated = []
    for recs in by_metric.values():
        res = peer_percentiles({i: r.value for i, r in recs.items()}, groups)
        for isin, pr in res.items():
            if pr.percentile is None:
                continue
            r = recs[isin]
            r.peer_percentile = round(pr.percentile, 4)
            r.meta = {**r.meta, "peer_level": pr.level, "peer_group": pr.group, "peer_n": pr.n,
                      **({"below_min_peers": True} if pr.below_min_peers else {})}
            updated.append(r)
    if save and updated:
        repo.save_metrics(session, updated)
    return updated


def compute_all(isins: Iterable[str], *, save: bool = True) -> dict[str, Any]:
    """Compute metrics for many companies, then peer percentiles. Returns a coverage summary."""
    all_records: list[MetricRecord] = []
    errors: dict[str, str] = {}
    for isin in isins:
        try:
            with session_scope() as s:
                all_records += compute_metrics(isin, session=s, save=save)
        except Exception as exc:  # one bad company must not stop the run
            log.exception("metrics failed for %s", isin)
            errors[isin] = f"{type(exc).__name__}: {exc}"
    with session_scope() as s:
        apply_peer_percentiles(s, all_records, save=save)
    return {"companies": len({r.isin for r in all_records}), "records": len(all_records),
            "coverage": coverage(all_records), "errors": errors}


def coverage(records: Iterable[MetricRecord]) -> dict[str, int]:
    """metric -> number of companies with a non-null latest value."""
    have: dict[str, set[str]] = defaultdict(set)
    seen: set[str] = set()
    for r in records:
        if r.metric.startswith("seg_rev_yoy:"):
            continue
        seen.add(r.metric)
        if r.value is not None:
            have[r.metric].add(r.isin)
    return {name: len(have.get(name, ())) for name in sorted(seen)}
