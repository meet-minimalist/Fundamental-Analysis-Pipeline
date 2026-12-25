"""Tiers, shortlist and the scoring service on seeded rows."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from stockintel.core import models as m
from stockintel.scoring.service import score_companies
from stockintel.scoring.tiers import shortlist, update_tiers

pytestmark = pytest.mark.db

AS_OF = date(2026, 12, 11)


def test_update_tiers(db_session, seed):
    pilot = seed.company(101, in_pilot=True, tier="A")
    event = seed.company(102, tier="A")
    seed.announcement(event, "Resignation of Statutory Auditors", date(2026, 12, 9))
    rated = seed.company(103, tier="C")
    seed.rating(rated, "CARE A", date(2026, 6, 1))
    plain = seed.company(104, tier="B")
    res = update_tiers(AS_OF, session=db_session)
    tiers = dict(db_session.execute(select(m.Company.isin, m.Company.tier).where(
        m.Company.id.in_([pilot.id, event.id, rated.id, plain.id]))).all())
    assert tiers == {pilot.isin: "C", event.isin: "C", rated.isin: "B", plain.isin: "A"}
    assert "pilot" in res["tier_c_reasons"][pilot.isin]
    assert res["tier_c_reasons"][event.isin][0].startswith("major_event:")
    assert res["counts"]["C"] >= 2


def test_shortlist_rules(db_session, seed):
    good = seed.company(111, tier="C")
    excluded = seed.company(112, tier="C")
    low = seed.company(113, tier="C")
    thin = seed.company(114, tier="C")
    tier_a = seed.company(115, tier="A")
    full = {"coverage": 0.9, "pillars": {}}
    seed.score(good, "total", 80.0, components=full)
    seed.score(excluded, "total", 90.0, components=full)
    seed.score(low, "total", 50.0, components=full)
    seed.score(thin, "total", 85.0, components={"coverage": 0.2})
    seed.score(tier_a, "total", 95.0, components=full)
    seed.flag(excluded, "going_concern_doubt", severity="exclude")
    seed.flag(good, "promoter_pledge_high", severity="warning")
    rows = shortlist(AS_OF, session=db_session)
    isins = [r["isin"] for r in rows]
    assert good.isin in isins
    for bad in (excluded, low, thin, tier_a):
        assert bad.isin not in isins
    me = next(r for r in rows if r["isin"] == good.isin)
    assert me["warning_flags"] == 1 and me["rank"] >= 1


def test_score_companies_saves_scores(db_session, seed):
    cs = [seed.company(120 + i, tier="C") for i in range(4)]
    for i, c in enumerate(cs):
        seed.metric(c, "roce_3y_avg", 10.0 + i, period_end=date(2026, 3, 31), period_type="FY", unit="pct")
        seed.metric(c, "debt_to_equity", 1.0 - 0.2 * i, period_type="I", unit="x")
        seed.metric(c, "pe_vs_own_history", None, period_type="D", reason="no history")
    seed.flag(cs[0], "surveillance_entry", severity="warning", first_seen=datetime(2026, 12, 1, tzinfo=UTC))
    recs = score_companies(db_session, cs, AS_OF)
    totals = {r.isin: r for r in recs if r.pillar == "total"}
    assert set(totals) == {c.isin for c in cs}
    assert totals[cs[3].isin].value > totals[cs[0].isin].value
    rows = db_session.execute(select(m.Score).where(m.Score.company_id == cs[3].id, m.Score.as_of == AS_OF)).scalars().all()
    assert {r.pillar for r in rows} >= {"total", "business_quality", "financial_health", "risk"}
    risk = next(r for r in rows if r.pillar == "risk")
    assert risk.components["components"]["warning_flag_count"]["value"] == 0.0
    val = next(r for r in rows if r.pillar == "valuation")
    assert val.value is None and "pe_vs_own_history" in val.components["missing"]


def test_peer_without_flag_check_has_no_flag_count(db_session, seed):
    peer = seed.company(195, tier="A")
    seed.metric(peer, "debt_to_equity", 0.4, period_type="I", unit="x")
    recs = score_companies(db_session, [peer], AS_OF)
    risk = next(r for r in recs if r.pillar == "risk")
    assert risk.components["components"]["warning_flag_count"]["value"] is None
