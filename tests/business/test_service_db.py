"""run_business on the test database (ISINs INE0BUSN...)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.contracts import (
    AnnouncementRecord,
    CompanyRecord,
    FinancialFactRecord,
    IndustryStatRecord,
)

pytestmark = pytest.mark.db

ISIN, PEER = "INE0BUSN0101", "INE0BUSN0102"
CR = Decimal(10_000_000)


def _seed(session) -> None:
    repo.save_companies(session, [
        CompanyRecord(isin=ISIN, name="Busn Infra Ltd", industry_sector="Construction", industry="Construction",
                      industry_basic="Civil Construction"),
        CompanyRecord(isin=PEER, name="Busn Peer Ltd", industry_sector="Construction", industry="Construction",
                      industry_basic="Civil Construction"),
    ])
    session.execute(text("UPDATE company SET primary_symbol = 'BUSNINFRA' WHERE isin = :i"), {"i": ISIN})
    facts = []
    for isin, revs in ((ISIN, [400, 500, 450, 650]), (PEER, [600, 500, 550, 350])):
        for qe, rev in zip([date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31), date(2026, 3, 31)], revs,
                           strict=True):
            facts.append(FinancialFactRecord(isin=isin, period_end=qe, period_type="Q", basis="consolidated",
                                             statement="pl", line_item="revenue_from_operations", value=rev * CR))
    for item, st, v in (("cash_from_operations", "cf", 200), ("purchase_of_ppe", "cf", 50), ("dividends_paid", "cf", 20),
                        ("profit_after_tax", "pl", 100), ("revenue_from_operations", "pl", 2000)):
        facts.append(FinancialFactRecord(isin=ISIN, period_end=date(2026, 3, 31), period_type="FY",
                                         basis="consolidated", statement=st, line_item=item, value=v * CR))
    repo.save_financial_facts(session, facts)
    # announcement with the company's symbol but an old ISIN (no company_id): must still be found
    repo.save_announcements(session, [
        AnnouncementRecord(exchange="NSE", exchange_ref="busn-1", symbol="BUSNINFRA", isin="INE0BUSN0199",
                           subject="Busn Infra has bagged an order worth Rs 1,200 crore from NHAI",
                           category="Bagging/Receiving of orders/contracts",
                           announced_at=datetime(2026, 2, 1, 10, tzinfo=UTC)),
    ])
    session.execute(text("UPDATE announcement SET classified_tags = '[\"order_win\"]'::jsonb, company_id = NULL "
                         "WHERE exchange_ref = 'busn-1'"))
    repo.save_industry_stats(session, [IndustryStatRecord(industry_key="Civil Construction", metric="consumption_bitumen",
                                                          period_end=date(2026, 3, 31), value=886.0,
                                                          unit="000 tonnes", source="ppac")])
    session.flush()


def test_run_business_code_only(db_session):
    from stockintel.analytics.business_service import run_business

    _seed(db_session)
    out = run_business(ISIN, session=db_session, use_llm=False, today=date(2026, 6, 30))
    assert out["status"] == "ok" and out["llm"]["status"] == "skipped"
    rows = {(r.metric, r.period_end): r for r in db_session.scalars(
        select(m.MetricValue).join(m.Company).where(m.Company.isin == ISIN))}
    # market share: 650 / (650 + 350) in Q4 FY26; 400 / 1000 in Q1
    assert rows[("market_share_listed_peers", date(2026, 3, 31))].value == pytest.approx(65.0)
    assert rows[("market_share_listed_peers", date(2025, 6, 30))].value == pytest.approx(40.0)
    # Reg 30 order win found by symbol
    assert rows[("order_wins_q_cr", date(2026, 3, 31))].value == pytest.approx(1200.0)
    assert rows[("order_book_to_revenue", date(2026, 6, 30))].value is None
    # capital allocation from XBRL
    assert rows[("capex_to_cfo", date(2026, 3, 31))].value == pytest.approx(0.25)
    assert rows[("dividend_payout", date(2026, 3, 31))].value == pytest.approx(20.0)
    assert rows[("customer_concentration", date(2026, 3, 31))].value is None
    assert out["modules"]["market_share"]["industry_data"][0]["metric"] == "consumption_bitumen"
    assert out["modules"]["order_book"]["order_driven"] is True


def test_run_business_with_mocked_llm(db_session, fake_llm, elecon_doc, monkeypatch):
    from stockintel.analytics import business_service as bs
    from stockintel.extract.base import ExtractionInput

    _seed(db_session)
    cid = db_session.scalar(select(m.Company.id).where(m.Company.isin == ISIN))
    doc = m.Document(company_id=cid, doc_type="annual_report", source="nse", sha256="busn" + "0" * 60,
                     parse_status="parsed", period_end=date(2026, 3, 31), title="AR FY26")
    db_session.add(doc)
    db_session.flush()
    pages, sections = elecon_doc
    monkeypatch.setattr(ExtractionInput, "from_db", classmethod(lambda cls, s, d: ExtractionInput(
        pages=pages, sections=sections, doc_type="annual_report", document_id=d, company_id=cid, isin=ISIN,
        company_name="Busn Infra", period_end=date(2026, 3, 31))))
    quote = ("The Company holds total unexecuted orders of about I 1,17,800 Lakhs (I 78,100 Lakhs for Gear Division "
             "and I 39,700 Lakhs for MHE Division) as on March 31, 2026.")

    def answer(messages):
        if "order book" in messages[0]["content"] and "=== Page 28 ===" in messages[1]["content"]:
            return {"order_book": [{"value_text": "I 1,17,800 Lakhs", "as_of_text": "March 31, 2026",
                                    "evidence": {"quote": quote, "page": 28}}]}
        return {}

    out = bs.run_business(ISIN, session=db_session, llm=fake_llm(answer), today=date(2026, 6, 30))
    assert out["llm"]["status"] == "ok" and out["llm"]["facts"] == 1
    facts = db_session.scalars(select(m.ExtractedFact).where(m.ExtractedFact.document_id == doc.id)).all()
    assert [(f.module, f.key, f.page, f.validated) for f in facts if f.validated] == [("order_book", "order_book", 28, True)]
    # modules that found nothing record "not_disclosed" (not validated)
    assert {f.module for f in facts if f.key == "not_disclosed"} == {"business_profile", "supply_chain", "customers",
                                                                     "capex", "mna"}
    v = db_session.scalar(select(m.MetricValue.value).where(m.MetricValue.company_id == cid,
                                                           m.MetricValue.metric == "order_book_to_revenue"))
    assert v == pytest.approx(1178.0 / 2000.0)  # order book / revenue TTM (4 quarters = 2,000 crore)
    # second run: the document + module is not read again
    llm2 = fake_llm(answer)
    out2 = bs.run_business(ISIN, session=db_session, llm=llm2, today=date(2026, 6, 30))
    assert out2["llm"]["facts"] == 0 and llm2.calls == []


def test_unknown_isin(db_session):
    from stockintel.analytics.business_service import run_business

    assert run_business("INE0BUSN0999", session=db_session, use_llm=False)["status"] == "unknown_isin"
