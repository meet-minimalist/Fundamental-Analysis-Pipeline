"""Save parsed XBRL to PostgreSQL (rolled back after each test)."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from stockintel.core import contracts as c
from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.xbrl.service import parse_and_save
from tests.conftest import fixture_path

pytestmark = pytest.mark.db

ISIN = "INE0XBRL0001"


def _company(session):
    repo.save_companies(session, [c.CompanyRecord(isin=ISIN, name="XBRL Test", listings=[c.ListingRecord(exchange="NSE", symbol="XBRLT")])])


def test_results_saved_and_idempotent(db_session):
    _company(db_session)
    path = fixture_path("xbrl", "canfinhome_results_2025-09-30.xml")
    s1 = parse_and_save(path, ISIN, "https://example/x.xml", session=db_session)
    n1 = db_session.scalar(select(func.count()).select_from(m.FinancialFact))
    parse_and_save(path, ISIN, session=db_session)
    assert db_session.scalar(select(func.count()).select_from(m.FinancialFact)) == n1 == s1.saved
    tmpl = db_session.scalar(select(m.Company.accounting_template).where(m.Company.isin == ISIN))
    assert tmpl == "nbfc"


def test_shareholding_saved(db_session):
    _company(db_session)
    parse_and_save(fixture_path("xbrl", "inoxwind_shareholding_2026-09-30.xml"), ISIN, session=db_session)
    pct = db_session.scalar(select(m.Shareholding.pct).where(m.Shareholding.category == "promoter"))
    assert pct == 44.18
    assert db_session.scalar(select(m.PledgeSnapshot.pledged_pct_of_promoter)) == 9.39
