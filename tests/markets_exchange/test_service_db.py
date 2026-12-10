"""Service persistence against the test database (run with -m db)."""

import contextlib
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from stockintel.core import repository as repo
from stockintel.core.contracts import AnnouncementRecord, CompanyRecord, ListingRecord
from stockintel.markets.india import exchange_service as svc
from stockintel.markets.india.exchange_common import IndustryInfo

ISIN = "INE0XEXC0011"


@pytest.fixture
def patched(db_session, monkeypatch):
    @contextlib.contextmanager
    def scope():
        yield db_session
        db_session.flush()

    monkeypatch.setattr(svc, "session_scope", scope)
    repo.save_companies(db_session, [CompanyRecord(
        isin=ISIN, name="Exchange Test Ltd",
        listings=[ListingRecord(exchange="NSE", symbol="XEXCTEST"), ListingRecord(exchange="BSE", symbol="999901")])])
    return db_session


@pytest.mark.db
def test_announcements_saved_with_type(patched):
    rec = AnnouncementRecord(exchange="NSE", exchange_ref="XEXC-1", symbol="XEXCTEST", isin=ISIN,
                             category="Credit Rating", subject="Test Ltd has informed the Exchange about Credit Rating",
                             announced_at=datetime(2026, 12, 10, 10, 0, tzinfo=UTC), attachment_url="https://x/y.pdf")
    assert svc._save_announcements([rec, rec]) == 1
    row = patched.execute(text("SELECT classified_type, raw, company_id FROM announcement "
                               "WHERE exchange_ref = 'XEXC-1'")).one()
    assert row[0] == "rating_rationale" and "rating" in row[1]["_classification"]["tags"] and row[2]


@pytest.mark.db
def test_industry_update_and_listing_lookup(patched):
    assert svc._listings_by_isin([ISIN])[ISIN] == {"NSE": "XEXCTEST", "BSE": "999901"}
    n = svc.update_industries([IndustryInfo(ISIN, "XEXCTEST", "Industrials", "Capital Goods",
                                            "Electrical Equipment", "Heavy Electrical Equipment", "bse")])
    assert n == 1
    row = patched.execute(text("SELECT industry_macro, industry_basic, meta->>'industry_source' FROM company "
                               "WHERE isin = :i"), {"i": ISIN}).one()
    assert tuple(row) == ("Industrials", "Heavy Electrical Equipment", "bse")
