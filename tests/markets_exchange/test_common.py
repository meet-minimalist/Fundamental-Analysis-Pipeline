from datetime import date, datetime, timedelta
from decimal import Decimal

from stockintel.core.contracts import CompanyRecord, ListingRecord
from stockintel.markets.india.exchange_common import (
    IST,
    fiscal_year_end_from_years,
    is_company_isin,
    is_quarter_end,
    merge_by_isin,
    normalize_company_name,
    parse_date,
    parse_datetime,
    period_end_from_text,
    period_type_from_range,
    stable_ref,
    to_float,
)


def test_parse_date_formats():
    assert parse_date("10-Dec-2026") == date(2026, 12, 10)
    assert parse_date("30-SEP-2026") == date(2026, 9, 30)
    assert parse_date("10 Dec 2026") == date(2026, 12, 10)
    assert parse_date("08-Dec-26") == date(2026, 12, 8)
    assert parse_date("2026-12-10T20:35:50.16") == date(2026, 12, 10)
    assert parse_date("-") is None and parse_date(None) is None


def test_parse_datetime_is_ist():
    dt = parse_datetime("10-Dec-2026 20:27:02")
    assert dt == datetime(2026, 12, 10, 20, 27, 2, tzinfo=IST)
    assert dt.utcoffset() == timedelta(hours=5, minutes=30)
    assert parse_datetime("2026-12-10T20:35:50.16").microsecond == 160000
    assert parse_datetime("27-JUN-2026 18:03:37").month == 6
    assert parse_datetime("29-Jan-2025 17:45").minute == 45


def test_numbers_and_ids():
    assert to_float("    45.04") == 45.04
    assert to_float("1,234.5") == 1234.5
    assert to_float("-") is None
    assert len(stable_ref("x" * 300)) == 160
    assert stable_ref("NSE", "bulk", 1) == "NSE:bulk:1"
    assert normalize_company_name("Gabriel India Ltd.") == normalize_company_name("GABRIEL INDIA LIMITED")
    assert is_company_isin("INE00LO01017") and not is_company_isin("INF205KA1BP1")


def test_period_end_from_text():
    assert period_end_from_text("the financial results for the period ended September 30, 2026") == date(2026, 9, 30)
    assert period_end_from_text("results for the quarter ended 30th June, 2026") == date(2026, 6, 30)
    assert period_end_from_text("for the period ended Jun 30, 2026 and other business") == date(2026, 6, 30)
    assert period_end_from_text("quarter and half year ended 31.12.2025") == date(2025, 12, 31)
    assert period_end_from_text("Half Yearly results for the period ended September 2026") == date(2026, 9, 30)
    assert period_end_from_text("Q2 FY27 earnings call") == date(2026, 9, 30)
    assert period_end_from_text("Transcript of the Q3 FY 2025-26 Earnings Call") == date(2025, 12, 31)
    assert period_end_from_text("q4 fy 24-25 call") == date(2025, 3, 31)
    assert period_end_from_text("Q1 FY2025/26 presentation") == date(2025, 6, 30)
    assert period_end_from_text("To consider Fund Raising") is None


def test_period_helpers():
    assert period_type_from_range(date(2024, 10, 1), date(2024, 12, 31)) == "Q"
    assert period_type_from_range(date(2024, 4, 1), date(2025, 3, 31)) == "FY"
    assert fiscal_year_end_from_years("2025", "2026") == date(2026, 3, 31)
    assert fiscal_year_end_from_years("2026", "2026") == date(2026, 12, 31)
    assert is_quarter_end(date(2026, 9, 30)) and not is_quarter_end(date(2026, 6, 18))


def test_merge_by_isin_keeps_both_listings():
    nse = CompanyRecord(isin="INE00LO01017", name="Craftsman Automation Limited", face_value=Decimal("5"),
                        listings=[ListingRecord(exchange="NSE", symbol="CRAFTSMAN", series_or_group="EQ")])
    bse = CompanyRecord(isin="INE00LO01017", name="Craftsman Automation Ltd", meta={"bse_scrip_id": "CRAFTSMAN"},
                        listings=[ListingRecord(exchange="BSE", symbol="543276", series_or_group="A")])
    only_bse = CompanyRecord(isin="INE117A01022", name="ABB India Limited",
                             listings=[ListingRecord(exchange="BSE", symbol="500002")])
    out = {c.isin: c for c in merge_by_isin([nse], [bse, only_bse])}
    c = out["INE00LO01017"]
    assert c.name == "Craftsman Automation Limited"
    assert [(x.exchange, x.symbol) for x in c.listings] == [("NSE", "CRAFTSMAN"), ("BSE", "543276")]
    assert c.meta["bse_scrip_id"] == "CRAFTSMAN"
    assert out["INE117A01022"].listings[0].exchange == "BSE"
    assert len(nse.listings) == 1  # inputs are not changed
