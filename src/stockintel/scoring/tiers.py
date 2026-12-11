"""Tiers and the "worth investment" shortlist.

Tier C (deep tier) = pilot companies + watchlist + companies with new major events
+ (mode ``india_all`` only) the top ``universe.deep_tier_size`` companies by total score.

Tier B = other active companies that have small documents worth a light LLM pass: a Reg 30 /
rating / regulatory announcement in the last 90 days, or a rating action in the last 365 days.
Tier A = all other companies (structured data only).

``shortlist(as_of)`` = tier C companies with total score >= ``shortlist.min_total_score``, no open
flag with a severity in ``shortlist.exclude_if_flag_severity``, ranked by score, at most ``max_size``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core.config import get_settings, load_yaml
from stockintel.core.universe import watchlist_isins

MAJOR_EVENT_DAYS = 7
MAJOR_EVENT_TAGS = {
    "auditor_resignation", "independent_director_resignation", "default", "fraud", "insolvency", "acquisition",
    "merger", "open_offer", "rating_downgrade", "rating_default", "issuer_not_cooperating", "regulatory_action",
}
TIER_B_ANNOUNCEMENT_DAYS = 90
TIER_B_ANNOUNCEMENT_TYPES = ("reg30_event", "rating_rationale", "regulatory_order")
TIER_B_RATING_DAYS = 365
# TODO(shared): move to config/scoring.yaml shortlist.min_coverage
MIN_TOTAL_COVERAGE = 0.5


def latest_totals(session: Session, as_of: date) -> dict[int, tuple[float | None, date, dict[str, Any]]]:
    """company_id -> (total score, as_of, components) of the latest total not after ``as_of``."""
    S = m.Score
    sub = (select(S.company_id, func.max(S.as_of).label("d"))
           .where(S.pillar == "total", S.as_of <= as_of).group_by(S.company_id).subquery())
    rows = session.execute(
        select(S.company_id, S.value, S.as_of, S.components)
        .join(sub, (sub.c.company_id == S.company_id) & (sub.c.d == S.as_of)).where(S.pillar == "total")
    ).all()
    return {cid: (v, d, comps or {}) for cid, v, d, comps in rows}


def major_event_companies(session: Session, as_of: date) -> dict[int, list[str]]:
    """Companies with a major event in the last 7 days (announcement tags or a new exclude flag)."""
    from stockintel.markets.india.announcement_rules import classify_announcement

    since = datetime.combine(as_of - timedelta(days=MAJOR_EVENT_DAYS), datetime.min.time(), UTC)
    out: dict[int, list[str]] = {}
    A = m.Announcement
    for a in session.execute(select(A).where(A.company_id.is_not(None), A.announced_at >= since)).scalars():
        tags = set(a.classified_tags or []) or set(classify_announcement(a)[2])
        hit = sorted(tags & MAJOR_EVENT_TAGS)
        if hit:
            out.setdefault(a.company_id, []).extend(hit)
    F = m.Flag
    for cid, rule_id in session.execute(
        select(F.company_id, F.rule_id).where(F.status == "open", F.severity == "exclude", F.first_seen >= since)
    ):
        out.setdefault(cid, []).append(f"flag:{rule_id}")
    return {k: sorted(set(v)) for k, v in out.items()}


def tier_b_companies(session: Session, as_of: date) -> set[int]:
    A, R = m.Announcement, m.RatingAction
    since_a = datetime.combine(as_of - timedelta(days=TIER_B_ANNOUNCEMENT_DAYS), datetime.min.time(), UTC)
    ids = {cid for (cid,) in session.execute(
        select(A.company_id).where(A.company_id.is_not(None), A.announced_at >= since_a,
                                   A.classified_type.in_(TIER_B_ANNOUNCEMENT_TYPES)).distinct())}
    ids |= {cid for (cid,) in session.execute(
        select(R.company_id).where(R.action_date >= as_of - timedelta(days=TIER_B_RATING_DAYS)).distinct())}
    return ids


def update_tiers(as_of: date, *, session: Session | None = None) -> dict[str, Any]:
    """Recompute tiers A / B / C for all companies and save them. Returns counts and changes."""
    if session is None:
        from stockintel.core.db import session_scope

        with session_scope() as s:
            return update_tiers(as_of, session=s)
    settings = get_settings()
    C = m.Company
    companies = session.execute(select(C.id, C.isin, C.tier, C.in_pilot, C.is_watchlist, C.status)).all()
    wl = watchlist_isins()
    reasons: dict[int, list[str]] = {}
    for cid, isin, _tier, pilot, watch, _status in companies:
        if pilot:
            reasons.setdefault(cid, []).append("pilot")
        if watch or isin in wl:
            reasons.setdefault(cid, []).append("watchlist")
    for cid, tags in major_event_companies(session, as_of).items():
        reasons.setdefault(cid, []).append("major_event:" + ",".join(tags))
    if settings.universe.mode == "india_all":
        totals = latest_totals(session, as_of)
        ranked = sorted(((v, cid) for cid, (v, _, _) in totals.items() if v is not None), reverse=True)
        for _, cid in ranked[: settings.universe.deep_tier_size]:
            reasons.setdefault(cid, []).append("top_score")
    tier_b = tier_b_companies(session, as_of)

    new_tier: dict[int, str] = {}
    for cid, _isin, _tier, _p, _w, status in companies:
        if cid in reasons:
            new_tier[cid] = "C"
        elif cid in tier_b and (status or "active") == "active":
            new_tier[cid] = "B"
        else:
            new_tier[cid] = "A"
    changes = []
    by_isin = {cid: isin for cid, isin, *_ in companies}
    for cid, _isin, old, *_ in companies:
        if new_tier[cid] != old:
            changes.append({"isin": by_isin[cid], "from": old, "to": new_tier[cid],
                            "reasons": reasons.get(cid, [])})
    for tier in ("A", "B", "C"):
        ids = [cid for cid, t in new_tier.items() if t == tier]
        for start in range(0, len(ids), 1000):
            session.execute(update(C).where(C.id.in_(ids[start:start + 1000])).values(tier=tier))
    counts = {t: sum(1 for v in new_tier.values() if v == t) for t in ("A", "B", "C")}
    return {"as_of": as_of.isoformat(), "mode": settings.universe.mode, "counts": counts,
            "changes": changes[:200], "changed": len(changes),
            "tier_c_reasons": {by_isin[c]: r for c, r in reasons.items()}}


def shortlist(as_of: date, *, session: Session | None = None) -> list[dict[str, Any]]:
    """The "worth investment" list (see module docstring)."""
    if session is None:
        from stockintel.core.db import session_scope

        with session_scope() as s:
            return shortlist(as_of, session=s)
    cfg = load_yaml("scoring").get("shortlist") or {}
    min_total = float(cfg.get("min_total_score", 65))
    exclude = list(cfg.get("exclude_if_flag_severity") or ["exclude"])
    max_size = int(cfg.get("max_size", 25))
    C, F = m.Company, m.Flag
    totals = latest_totals(session, as_of)
    excluded = {cid for (cid,) in session.execute(
        select(F.company_id).where(F.status == "open", F.severity.in_(exclude)).distinct())}
    warn = dict(session.execute(select(F.company_id, func.count()).where(
        F.status == "open", F.severity == "warning").group_by(F.company_id)).all())
    rows = []
    for c in session.execute(select(C).where(C.tier == "C")).scalars():
        v, d, comps = totals.get(c.id, (None, None, {}))
        if v is None or v < min_total or c.id in excluded:
            continue
        if float(comps.get("coverage", 1.0)) < MIN_TOTAL_COVERAGE:
            continue
        rows.append({"isin": c.isin, "symbol": c.primary_symbol, "name": c.name, "industry": c.industry_basic,
                     "total": v, "score_as_of": d.isoformat() if d else None,
                     "coverage": comps.get("coverage"), "pillars": comps.get("pillars", {}),
                     "warning_flags": int(warn.get(c.id, 0))})
    rows.sort(key=lambda r: (-r["total"], r["warning_flags"], r["isin"]))
    for i, r in enumerate(rows[:max_size], start=1):
        r["rank"] = i
    return rows[:max_size]
