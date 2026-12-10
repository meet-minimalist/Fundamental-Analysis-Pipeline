from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from stockintel.core import contracts as c
from stockintel.core import models as m
from stockintel.core import repository as repo

pytestmark = pytest.mark.db


def _company(session):
    ids = repo.save_companies(
        session,
        [c.CompanyRecord(isin="INE000TEST01", name="Test Co", listings=[c.ListingRecord(exchange="NSE", symbol="TST")])],
    )
    return ids["INE000TEST01"]


def test_save_companies_is_idempotent(db_session):
    cid = _company(db_session)
    assert _company(db_session) == cid
    assert db_session.scalar(select(func.count()).select_from(m.Listing)) == 1


def test_financial_facts_upsert_overwrites(db_session):
    _company(db_session)
    rec = c.FinancialFactRecord(
        isin="INE000TEST01", period_end=date(2025, 3, 31), period_type="FY", basis="consolidated",
        statement="pl", line_item="revenue", value=Decimal("100"),
    )
    repo.save_financial_facts(db_session, [rec])
    rec.value = Decimal("120")
    repo.save_financial_facts(db_session, [rec])
    values = db_session.scalars(select(m.FinancialFact.value)).all()
    assert values == [Decimal("120.0000")]


def test_unknown_isin_is_skipped(db_session):
    n = repo.save_shareholding(
        db_session, [c.ShareholdingRecord(isin="INE999999999", period_end=date(2025, 3, 31), category="promoter", pct=50)]
    )
    assert n == 0


def test_prices_resolve_by_symbol(db_session):
    _company(db_session)
    repo.save_prices(db_session, [c.PriceBar(exchange="NSE", symbol="TST", trade_date=date(2026, 12, 1), close=10.5)])
    assert db_session.scalar(select(m.PriceDaily.close)) == 10.5


def test_flags_refresh_open_flag(db_session):
    _company(db_session)
    f = c.FlagRecord(isin="INE000TEST01", rule_id="promoter_pledge_high", severity="warning", title="x")
    repo.save_flags(db_session, [f])
    f.title = "y"
    repo.save_flags(db_session, [f])
    rows = db_session.scalars(select(m.Flag)).all()
    assert len(rows) == 1 and rows[0].title == "y"


def test_source_health_degrades_then_down(db_session):
    for _ in range(3):
        repo.record_source_health(db_session, "nse", ok=False, error="HTTP 403")
    db_session.flush()
    assert db_session.get(m.SourceHealth, "nse").status == "down"
    repo.record_source_health(db_session, "nse", ok=True)
    db_session.flush()
    assert db_session.get(m.SourceHealth, "nse").status == "up"
