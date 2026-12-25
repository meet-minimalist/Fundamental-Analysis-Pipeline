"""Units, signs and bases that were wrong in the first reports."""

from __future__ import annotations

from datetime import date

import pytest

from stockintel.analytics.capital_allocation import incremental_roce
from stockintel.analytics.customers import compute_customer_metrics, joint_customers, pick_export_share
from stockintel.analytics.forensic import beneish, year_data
from stockintel.analytics.ratios import compute_ratios
from stockintel.analytics.timeseries import FinData
from stockintel.extract.guidance import parse_due_period, parse_target
from stockintel.extract.remuneration import parse_amount_inr, parse_change, parse_ratio
from stockintel.markets.india.cra.indiaratings import parse_issuer_details
from stockintel.scoring.redflags import _NOT_ISSUE_RX, _party

FY25, FY26, SEP26 = date(2025, 3, 31), date(2026, 3, 31), date(2026, 9, 30)
CR = 1e7


def F(item, value, end=FY26, pt="FY", stmt="pl", basis="consolidated"):
    return {"period_end": end, "period_type": pt, "basis": basis, "statement": stmt, "line_item": item,
            "dimension": "", "value": value, "unit": "INR"}


@pytest.mark.parametrize(("text", "value"), [
    ("(6.26)", -6.26), ("-76", -76), ("-57%", -57), ("(15.49 %)", -15.49), ("(22.48)%", -22.48), ("12.30%", 12.3),
    ("−3.26", -3.26), ("10-12%", 10), ("-", None), ("8% (FY26)", 8), ("N.A.", None)])
def test_pay_change_sign(text, value):
    assert parse_change(text) == value


def test_pay_ratio_and_amount():
    assert [parse_ratio(t) for t in ("1:69", "94:1", "30 : 1", "303.25", "263.35 :1", "NA")] == [
        69, 94, 30, 303.25, 263.35, None]
    assert parse_amount_inr("1,96,92,000", "in `") == 19692000
    assert parse_amount_inr("3,24,000", None) == 324000
    assert parse_amount_inr("1,250", "Rs. in '000") == 1250000
    assert parse_amount_inr("1,250", "(₹ 000s)") == 1250000
    assert parse_amount_inr("125.40", "Rs. in Lakhs") == 12540000


def test_india_ratings_amounts_are_million():
    data = [{"name": "X", "ratingsList": [{"rating": "IND A/Stable", "instrumentName": "Bank loan", "amount": 9280.3}]}]
    assert float(parse_issuer_details(data, "1", SEP26)[0].amount_cr) == pytest.approx(928.03)


@pytest.mark.parametrize(("text", "expected"), [
    ("5 billion dollars aggregate capex", (5000, 5000, "usd_mn")),
    ("aggregate capex of approximately $5 billion", (5000, 5000, "usd_mn")),
    ("USD330 million", (330, 330, "usd_mn")),
    ("nearly EUR 7 million of business", (7, 7, "eur_mn")),
    ("USD7 million-USD8 million sale", (7, 7, "usd_mn")),
    ("over $1.5 billion", (1500, None, "usd_mn")),
    ("about 14 to 15 crores litres", (14e7, 15e7, "litres")),
    ("8 million kilometres of fibre", (8e6, 8e6, "km")),
    ("5 lakh tonnes", (5e5, 5e5, "tonnes")),
    ("Rs 500 crore capex", (500, 500, "inr_cr")), ("INR 5 billion", (500, 500, "inr_cr")),
    ("2,300 to 2,400 crores", (2300, 2400, "inr_cr")), ("15-18% growth", (15, 18, "pct")),
    ("50 crore for 100 MW", (50, 50, "inr_cr"))])
def test_guidance_units(text, expected):
    low, high, unit = parse_target(text)
    assert unit == expected[2]
    assert (low, high) == (pytest.approx(expected[0]), expected[1] and pytest.approx(expected[1]))


def test_half_of_a_two_year_label():
    assert parse_due_period("H2 FY2026–27", date(2026, 10, 31)) == date(2027, 3, 31)
    assert parse_due_period("Q3 FY26-27", date(2026, 10, 31)) == date(2026, 12, 31)
    assert parse_due_period("FY2026-27", date(2026, 10, 31)) == date(2027, 3, 31)


def test_export_share_full_year_and_whole_company():
    fd = FinData([F("revenue_from_operations", 6321 * CR)])
    own = FinData([F("revenue_from_operations", 5000 * CR, basis="standalone")])

    def E(end, quote="", **v):
        return {"key": "export_share", "module": "customers", "value": v, "period_end": end, "quote": quote, "page": 1}

    quarter = E(SEP26, amount_text="INR 25 crore")
    year = E(FY26, amount_text="55.01 Crores")
    assert pick_export_share([quarter, year], fd, own)[0] == pytest.approx(0.8703, abs=1e-3)
    assert pick_export_share([quarter], fd, own) is None
    division = E(FY26, share_text="approximately 37% of the Insulators division's revenue")
    assert pick_export_share([division, E(FY26, share_text="5.28%")], fd, own)[0] == 5.28
    parent = E(FY26, basis="standalone", amount_text="500 crore")
    assert pick_export_share([parent], fd, own)[0] == pytest.approx(10.0)
    assert pick_export_share([E(FY26, share_text="0.33")], fd, own) is None  # no unit: 0.33% or 33%?


def test_export_share_from_regions():
    fd = FinData([F("revenue_from_operations", 1000 * CR)])

    def G(region, amount):
        return {"key": "geography_revenue", "module": "customers", "period_end": FY26, "quote": "", "page": 1,
                "value": {"basis": "consolidated", "region": region, "amount_text": amount}}

    assert pick_export_share([G("Europe", "200 crore"), G("India", "300 crore")], fd)[0] == pytest.approx(70)
    assert pick_export_share([G("Europe", "200 crore")], fd) is None  # one region is not all exports
    assert pick_export_share([G("Outside India", "55 (₹ In Crore)")], fd)[0] == pytest.approx(5.5)


def test_customer_count_and_basis():
    fd = FinData([F("revenue_from_operations", 8000 * CR)])
    own = FinData([F("revenue_from_operations", 5000 * CR, basis="standalone")])
    f = {"key": "major_customer", "module": "customers", "period_end": FY26, "page": 1, "quote": "",
         "value": {"basis": "standalone", "amount_text": "1,000 crores (two largest customers combined)"}}
    got = {r.metric: r.value for r in compute_customer_metrics("INE000XBRL01", [f], fd, fd_own=own)[0]}
    assert (got["customer_concentration"], got["major_customer_count"]) == (20.0, 2.0)
    assert joint_customers({"name": "Customer 1"}, "top 5 customers") == 1
    assert joint_customers({"name": "Three customer groups (combined)"}, "") == 3
    assert joint_customers({}, "Revenue from customers individually contributing more than 10%") is None
    fund = {**f, "value": {"name": "UTI Mutual Fund", "basis": "consolidated", "share_text": "72%"}}
    got = {r.metric: r.value for r in compute_customer_metrics("INE000XBRL01", [fund], fd, fd_own=own)[0]}
    assert (got["customer_concentration"], got["major_customer_count"]) == (None, None)


def test_current_investments_are_counted_once():
    fd = FinData([F("revenue_from_operations", 100), F("current_assets", 60, pt="I", stmt="bs"),
                  F("current_investments", 30, pt="I", stmt="bs"), F("non_current_investments", 5, pt="I", stmt="bs")])
    assert year_data(fd, FY26)["investments"] == 5


def test_small_other_assets_give_no_quality_signal():
    base = {"revenue": 100, "cogs": 60, "receivables": 10, "current_assets": 90, "ppe": 9, "total_assets": 100,
            "depreciation": 1, "sga": 10, "current_liabilities": 20, "lt_debt": 1, "pat": 5, "cfo": 5}
    assert beneish({**base, "current_assets": 87}, base)[1]["components"]["aqi"] == 1.0
    assert beneish({**base, "current_assets": 71}, {**base, "current_assets": 81})[1]["components"]["aqi"] == 2.0


def test_zero_capex_is_missing():
    base = [F("cash_from_operations", 50, stmt="cf"), F("purchase_of_ppe", 0, stmt="cf"),
            F("depreciation_amortisation", 9)]
    assert FinData(base).get("capex", "FY", FY26) is None
    net = FinData([*base, F("proceeds_from_sale_of_ppe", -34, stmt="cf")])
    assert (net.get("capex", "FY", FY26), net.get("fcf", "FY", FY26)) == (34, 16)


def test_group_dividend_is_at_least_the_parent_dividend():
    facts = [F("revenue_from_operations", 9), F("dividends_paid", 1.7, stmt="cf"),
             F("dividends_paid", 122, stmt="cf", basis="standalone")]
    assert FinData(facts).get("dividends_paid", "FY", FY26) == 122


def test_asset_manager_has_no_lending_ratios():
    facts = [F("loans", 1, pt="I", stmt="bs"), F("total_assets", 100, pt="I", stmt="bs"),
             F("revenue_from_operations", 50), F("finance_costs", 1), F("interest_earned", 5),
             F("employee_benefit_expense", 20), F("other_expenses", 5)]
    got = {r.metric: r for r in compute_ratios(FinData(facts, template="nbfc"), "INE000XBRL01")}
    assert got["nim_proxy"].value is None and "not a lender" in got["nim_proxy"].meta["reason"]


def test_incremental_roce_needs_capital_growth():
    facts = []
    for end, ebit, eq in ((FY25, 10, 100), (FY26, 30, 102)):
        facts += [F("profit_before_exceptional_items", ebit, end), F("finance_costs", 0, end),
                  F("total_equity", eq, end, "I", "bs"), F("borrowings", 0, end, "I", "bs"),
                  F("revenue_from_operations", 200, end)]
    assert incremental_roce(FinData(facts), "INE000XBRL01", FY26).value is None


def test_filings_that_are_no_share_issue():
    for t in ("Monitoring Agency Report under Regulation 173A", "Statement Of Nil Deviation/ Variation rights issue",
              "Acquisition Cupid Limited has informed the Exchange about Conversion of 30,00,000 Warrants",
              "allotment of 50000 securities pursuant to Non Convertible Securities", "Allotment of Warrants Change in RTA"):
        assert _NOT_ISSUE_RX.search(t), t
    for t in ("allotment of 12,50,000 equity shares pursuant to Preferential Issue",
              "proposed acquisition of controlling stake - Preferential Issue Of Equity Shares And Warrants"):
        assert not _NOT_ISSUE_RX.search(t), t


def test_party_names():
    assert _party("The Great Eastern Shipping Company Ltd #3") == _party("Great Eastern Shipping Co. Ltd.")
    assert _party("Sumitomo Chemical Company, Limited") != _party("Sumitomo Chemical India Ltd.")
