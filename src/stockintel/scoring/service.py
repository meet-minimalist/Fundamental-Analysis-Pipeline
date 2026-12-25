"""Scoring service (entry points for the job scheduler).

* ``run_red_flags(as_of, isins=None)`` - red flags for the given companies (default: scoring set)
* ``score_all(as_of)``  - red flags, then pillar + total scores for tier-C / pilot / watchlist companies
  and every peer company that has metrics; saved with ``repository.save_scores``
* ``update_tiers(as_of)`` - see ``stockintel.scoring.tiers``
* ``shortlist(as_of)``    - see ``stockintel.scoring.tiers``
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.db import session_scope
from stockintel.core.logging import get_logger
from stockintel.scoring import redflags
from stockintel.scoring.pillars import component_metrics, compute_scores, scoring_config
from stockintel.scoring.tiers import shortlist, update_tiers  # noqa: F401  (public entry points)

log = get_logger(__name__)

# metrics older than this are not used for scores (stale data)
MAX_METRIC_AGE_DAYS = 2 * 365
# components computed here, not stored in metric_value
DERIVED_COMPONENTS = ("warning_flag_count",)


def scoring_companies(session: Session) -> list[m.Company]:
    """Tier C / pilot / watchlist companies + companies that have any metric value."""
    C, M = m.Company, m.MetricValue
    with_metrics = select(M.company_id).where(M.value.is_not(None)).distinct()
    return list(session.execute(
        select(C).where(or_(C.tier == "C", C.in_pilot.is_(True), C.is_watchlist.is_(True), C.id.in_(with_metrics)))
        .order_by(C.isin)).scalars())


def deep_companies(session: Session) -> list[m.Company]:
    C = m.Company
    return list(session.execute(
        select(C).where(or_(C.tier == "C", C.in_pilot.is_(True), C.is_watchlist.is_(True))).order_by(C.isin)).scalars())


def companies_by_isin(session: Session, isins: Iterable[str]) -> list[m.Company]:
    return list(session.execute(select(m.Company).where(m.Company.isin.in_(list(isins)))).scalars())


def load_metric_inputs(
    session: Session, company_ids: list[int], metrics: list[str], as_of: date
) -> dict[int, dict[str, tuple[float | None, date | None]]]:
    """Latest non-null value per company and metric (not after as_of, not older than MAX_METRIC_AGE_DAYS)."""
    M = m.MetricValue
    out: dict[int, dict[str, tuple[float | None, date | None]]] = {cid: {} for cid in company_ids}
    if not company_ids or not metrics:
        return out
    rows = session.execute(
        select(M.company_id, M.metric, M.value, M.period_end)
        .where(M.company_id.in_(company_ids), M.metric.in_(metrics), M.value.is_not(None),
               M.period_end <= as_of + timedelta(days=1), M.period_end >= as_of - timedelta(days=MAX_METRIC_AGE_DAYS))
        .order_by(M.period_end)
    ).all()
    for cid, metric, value, pend in rows:
        out[cid][metric] = (float(value), pend)  # ascending order: the last one wins
    return out


def warning_flag_counts(session: Session, company_ids: list[int]) -> dict[int, int]:
    F = m.Flag
    return dict(session.execute(
        select(F.company_id, func.count()).where(F.company_id.in_(company_ids), F.status == "open",
                                                 F.severity.in_(["warning", "exclude"])).group_by(F.company_id)).all())


def run_red_flags(as_of: date, isins: Iterable[str] | None = None, *, session: Session | None = None) -> dict[str, Any]:
    if session is None:
        with session_scope() as s:
            return run_red_flags(as_of, isins, session=s)
    companies = companies_by_isin(session, isins) if isins is not None else deep_companies(session)
    return redflags.run_flags(session, companies, as_of)


def score_companies(session: Session, companies: list[m.Company], as_of: date) -> list[Any]:
    """Compute and save scores for ``companies`` (percentiles inside this set). Returns ScoreRecords."""
    cfg = scoring_config()
    metrics = [x for x in component_metrics(cfg) if x not in DERIVED_COMPONENTS]
    ids = [c.id for c in companies]
    data = load_metric_inputs(session, ids, metrics, as_of)
    flags = warning_flag_counts(session, ids)
    inputs: dict[str, dict[str, tuple[float | None, date | None]]] = {}
    groups: dict[str, dict[str, str | None]] = {}
    # Red-flag rules run only for these companies. For a numbers-only peer, "no flags" means "not checked".
    checked = {c.id for c in deep_companies(session)}
    for c in companies:
        vals = data.get(c.id, {})
        if not vals:
            continue  # no metric at all: nothing to score
        vals = dict(vals)
        if c.id in checked and "warning_flag_count" in component_metrics(cfg):
            vals["warning_flag_count"] = (float(flags.get(c.id, 0)), as_of)
        inputs[c.isin] = vals
        groups[c.isin] = {"industry_basic": c.industry_basic, "industry": c.industry, "industry_sector": c.industry_sector}
    records = compute_scores(inputs, groups, as_of, cfg)
    if records:
        repo.save_scores(session, records)
    return records


def score_all(as_of: date, *, with_flags: bool = True) -> dict[str, Any]:
    """Red flags for the deep tier, then scores for the scoring set. Returns a summary."""
    with session_scope() as s:
        flag_summary = redflags.run_flags(s, deep_companies(s), as_of) if with_flags else {}
    with session_scope() as s:
        companies = scoring_companies(s)
        records = score_companies(s, companies, as_of)
        deep = {c.isin for c in deep_companies(s)}
    totals = sorted(((r.value, r.isin, r.components.get("coverage")) for r in records
                     if r.pillar == "total" and r.value is not None), reverse=True)
    return {
        "as_of": as_of.isoformat(),
        "companies_considered": len(companies),
        "companies_scored": len(totals),
        "deep_scored": sum(1 for _, i, _ in totals if i in deep),
        "top": [{"isin": i, "total": v, "coverage": cov} for v, i, cov in totals[:10]],
        "flags": {k: v for k, v in flag_summary.items() if k != "unknown_by_rule"},
        "unknown_by_rule": flag_summary.get("unknown_by_rule", {}),
    }
