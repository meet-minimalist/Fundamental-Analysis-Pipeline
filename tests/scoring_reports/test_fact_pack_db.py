"""Fact pack from seeded rows; company report, digest and alerts files + report rows."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import select

from stockintel.core import models as m
from stockintel.core.storage import Storage
from stockintel.reports.fact_pack import build_fact_pack
from stockintel.reports.render import DISCLAIMER
from stockintel.reports.service import build_alerts, build_company_report, build_weekly_digest

pytestmark = pytest.mark.db

AS_OF = date(2026, 12, 11)


def seeded_company(seed, db_session):
    c = seed.company(201, name="Pack Test Industries Ltd", symbol="PACKT", tier="C", in_pilot=True)
    # 8 quarters + 2 years of P&L, cash flow and balance sheet
    quarters = [date(2024, 12, 31), date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31),
                date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30)]
    for i, q in enumerate(quarters):
        seed.fact(c, "revenue_from_operations", q, 1e9 + i * 5e7, period_type="Q")
        seed.fact(c, "total_expenses", q, 8e8 + i * 4e7, period_type="Q")
        seed.fact(c, "profit_after_tax", q, 1.2e8 + i * 1e6, period_type="Q")
    for fy, rev in ((date(2025, 3, 31), 4.2e9), (date(2026, 3, 31), 4.6e9)):
        seed.fact(c, "revenue_from_operations", fy, rev)
        seed.fact(c, "cash_from_operations", fy, 5e8, statement="cf")
        seed.fact(c, "total_equity", fy, 3e9, period_type="I", statement="bs")
    seed.metric(c, "roe", 14.2, unit="pct")
    seed.metric(c, "pe_ttm", 22.5, period_end=AS_OF, period_type="D", unit="x")
    seed.metric(c, "guidance_hit_rate", 60.0, unit="pct")
    seed.metric(c, "customer_concentration", 35.0, period_end=date(2026, 3, 31), period_type="FY", unit="pct")
    db_session.add(m.PriceDaily(company_id=c.id, exchange="NSE", trade_date=AS_OF - timedelta(days=1), close=250.0,
                                traded_value=1e8))
    seed.score(c, "total", 61.0, components={"coverage": 0.7, "pillars": {}})
    seed.score(c, "business_quality", 70.0, components={
        "coverage": 0.5, "missing": [], "weight": 0.2,
        "components": {"roce_3y_avg": {"value": 20.0, "percentile": 80.0, "score": 80.0, "weight": 0.35,
                                       "direction": "higher_better", "peer_level": "industry", "peer_n": 6}}})
    f = seed.flag(c, "promoter_pledge_high")
    f.evidence = {"summary": "40% pledged", "sources": [{"label": "pledge", "url": "https://example.test/shp.xml"}]}
    seed.rating(c, "CARE A-", date(2026, 8, 1), action="downgraded", outlook="Negative")
    seed.regulatory(c, "NSE", "fine", "NSE fine for Reg 17", date(2026, 6, 30), amount=50000)
    seed.extracted(c, "business_profile", "product", {"name": "Valves", "share_text": "60% of revenue"},
                   date(2026, 3, 31), page=14)
    seed.extracted(c, "audit", "opinion", {"basis": "standalone", "opinion_type": "unmodified"}, date(2026, 3, 31))
    seed.announcement(c, "Award of order worth Rs 120 crore", AS_OF - timedelta(days=5),
                      category="Bagging/Receiving of orders/contracts")
    db_session.add(m.ThirdPartyReport(company_id=c.id, publisher="ICICI Securities", report_type="broker",
                                      title="Pack Test - initiating coverage", url="https://example.test/tp.pdf",
                                      rating="buy", target_price=300, summary="positive: strong order book"))
    db_session.flush()
    return c


def test_fact_pack_contents(db_session, seed):
    c = seeded_company(seed, db_session)
    pack = build_fact_pack(db_session, c.isin, AS_OF)
    json.dumps(pack)  # JSON-serialisable
    assert pack["company"]["symbol"] == "PACKT"
    assert pack["price"]["close"] == 250.0
    assert pack["scores"]["total"] == 61.0
    assert pack["scores"]["pillars"]["business_quality"]["components"]["roce_3y_avg"]["score"] == 80.0
    assert pack["valuation"]["pe_ttm"]["value"] == 22.5
    fin = pack["financials"]
    assert len(fin["quarters"]["periods"]) == 8 and "ebitda_margin_pct" in fin["quarters"]["rows"]
    assert fin["years"]["periods"] == ["2025-03-31", "2026-03-31"]
    assert pack["flags"]["counts"]["warning"] == 1 and pack["flags"]["open"][0]["src"]
    assert pack["ratings"][0]["action"] == "downgraded" and pack["ratings"][0]["src"]
    assert pack["regulatory"]["fines_count"] == 1
    assert pack["management"]["metrics"]["guidance_hit_rate"]["value"] == 60.0
    assert pack["business"]["metrics"]["customer_concentration"]["value"] == 35.0
    bp = pack["business"]["facts"]["business_profile"][0]
    src = next(s for s in pack["sources"] if s["id"] == bp["src"])
    assert src["document_id"] and src["page"] == 14
    assert pack["audit"][0]["key"] == "opinion"
    assert pack["events"] and "order_win" in pack["events"][0]["tags"]
    assert pack["third_party"][0]["target_price"] == 300.0
    assert "no guidance ledger (transcripts not processed)" in pack["data_gaps"]
    assert pack["changes"] == []


def test_company_report_files_and_row(db_session, seed, tmp_path):
    c = seeded_company(seed, db_session)
    st = Storage(tmp_path)
    res = build_company_report(c.isin, AS_OF, use_llm=False, storage=st, session=db_session)
    md = Path(res["md"]).read_text(encoding="utf-8")
    assert md.rstrip().endswith(DISCLAIMER) and "Pack Test Industries Ltd (PACKT)" in md
    assert all(v == "pending" for v in res["narrative"].values())
    doc = pymupdf.open(res["pdf"])
    assert doc.page_count == res["pages"] >= 2
    assert "Page 1 of" in doc[0].get_text()
    facts = json.loads(Path(res["facts"]).read_text(encoding="utf-8"))
    assert facts["company"]["isin"] == c.isin and "narrative" in facts
    row = db_session.get(m.Report, res["report_id"])
    assert row.kind == "company" and row.company_id == c.id and row.score_total == 61.0
    # a second report one week later sees the first as "previous"
    seed.score(c, "total", 70.0, as_of=AS_OF + timedelta(days=7), components={"coverage": 0.7})
    res2 = build_company_report(c.isin, AS_OF + timedelta(days=7), use_llm=False, storage=st, session=db_session)
    facts2 = json.loads(Path(res2["facts"]).read_text(encoding="utf-8"))
    assert facts2["previous_as_of"] == AS_OF.isoformat()
    assert any(ch["kind"] == "score" for ch in facts2["changes"])
    # rebuilding the same day replaces the row
    build_company_report(c.isin, AS_OF, use_llm=False, storage=st, session=db_session)
    n = db_session.execute(select(m.Report).where(m.Report.company_id == c.id, m.Report.as_of == AS_OF)).scalars().all()
    assert len(n) == 1


def test_weekly_digest_and_alerts(db_session, seed, tmp_path):
    c = seeded_company(seed, db_session)
    total = db_session.execute(select(m.Score).where(m.Score.company_id == c.id, m.Score.pillar == "total")).scalar_one()
    total.value, total.components = 80.0, {"coverage": 0.9, "pillars": {}}
    db_session.add(m.ExpectedEvent(company_id=c.id, event_type="results", period_end=date(2026, 12, 31),
                                   due_date=AS_OF + timedelta(days=5), status="expected"))
    db_session.flush()
    st = Storage(tmp_path)
    res = build_weekly_digest(AS_OF, storage=st, session=db_session)
    md = Path(res["md"]).read_text(encoding="utf-8")
    assert "Pack Test Industries Ltd (PACKT)" in md and md.rstrip().endswith(DISCLAIMER)
    assert "Results for period 2026-12-31" in md
    row = db_session.get(m.Report, res["report_id"])
    assert row.kind == "weekly_digest" and row.company_id is None
    assert pymupdf.open(res["pdf"]).page_count >= 1
    al = build_alerts(AS_OF, days=7, storage=st, session=db_session)
    text = Path(al["md"]).read_text(encoding="utf-8")
    assert "Award of order" in text and db_session.get(m.Report, al["report_id"]).kind == "alerts"


def test_unknown_isin_raises(db_session):
    with pytest.raises(KeyError):
        build_fact_pack(db_session, "INE0SCOR9999", AS_OF)

