from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import text

from stockintel.core import repository as repo
from stockintel.core.contracts import CompanyRecord, ListingRecord, RegulatoryActionRecord, SurveillanceRecord
from stockintel.markets.india import risk_service as svc
from stockintel.markets.india.entity_match import EntityMatcher

pytestmark = pytest.mark.db


@pytest.fixture
def companies(db_session):
    repo.save_companies(db_session, [
        CompanyRecord(isin="INE0RISK0011", name="Zyqorix Polymers Ltd.",
                      listings=[ListingRecord(exchange="NSE", symbol="ZYQRISK")]),
        CompanyRecord(isin="INE0RISK0022", name="Velmora Textiles Ltd.",
                      listings=[ListingRecord(exchange="NSE", symbol="VELRISK")]),
    ])
    return db_session


def test_regulatory_match_and_save(companies):
    s = companies
    matcher = EntityMatcher.from_session(s, isins=["INE0RISK0011", "INE0RISK0022"])
    recs = [
        RegulatoryActionRecord(regulator="SEBI", action_type="penalty", title="Adjudication Order in the matter of "
                               "Zyqorix Polymers Limited", order_date=date(2026, 12, 1),
                               entities=["Zyqorix Polymers Limited"], source_ref="sebi:test-risk-1"),
        RegulatoryActionRecord(regulator="SEBI", action_type="order", title="Order in the matter of Zyqorix "
                               "Polymers Private Limited", order_date=date(2026, 12, 1),
                               entities=["Zyqorix Polymers Private Limited"], source_ref="sebi:test-risk-2"),
        RegulatoryActionRecord(regulator="NSE", action_type="fine", title="fine", order_date=date(2026, 9, 30),
                               entities=["Velmora Textiles Limited", "VELRISK"], source_ref="nse_sop:test-risk-3"),
    ]
    items = svc.match_regulatory(matcher, recs[:2]) + svc.match_regulatory(matcher, recs[2:], symbol_index=1)
    assert svc.save_matched_actions(s, items) == 3
    rows = {r.source_ref: r for r in s.execute(text(
        "select source_ref, company_id, match_status, match_confidence from regulatory_action "
        "where source_ref like '%test-risk%'"))}
    assert rows["sebi:test-risk-1"].match_status == "needs_review" and rows["sebi:test-risk-1"].company_id
    assert rows["sebi:test-risk-2"].match_status == "rejected" and rows["sebi:test-risk-2"].company_id is None
    assert rows["nse_sop:test-risk-3"].match_status == "confirmed"


def test_surveillance_saved_by_symbol(companies):
    n = repo.save_surveillance(companies, [
        SurveillanceRecord(exchange="NSE", symbol="VELRISK", measure="ASM_LT", stage="I", as_of=date(2026, 12, 10)),
        SurveillanceRecord(exchange="NSE", symbol="UNKNOWNX", measure="GSM", stage="0", as_of=date(2026, 12, 10)),
    ])
    assert n == 1
