"""Analytics tests on small hand-made series. Expected values are calculated by hand (shown in comments)."""

from __future__ import annotations

from datetime import date

import pytest

from stockintel.analytics.forensic import altman_z2, beneish, piotroski, sloan_accruals
from stockintel.analytics.growth import compute_growth
from stockintel.analytics.ownership import compute_ownership
from stockintel.analytics.peers import peer_percentiles
from stockintel.analytics.ratios import compute_ratios
from stockintel.analytics.timeseries import FinData, cagr, growth
from stockintel.analytics.valuation import compute_valuation, dcf_value, own_history_percentile, reverse_dcf
from stockintel.core.contracts import PledgeRecord, ShareholdingRecord

ISIN = "INE000XBRL01"
FY26 = date(2026, 3, 31)


def F(item, value, end, pt, stmt="pl", basis="standalone", dim=""):
    return {"period_end": end, "period_type": pt, "basis": basis, "statement": stmt, "line_item": item,
            "dimension": dim, "value": value, "unit": "INR"}


def by_name(records):
    return {r.metric: r for r in records}


# --------------------------------------------------------------------------- timeseries


def test_quarter_derivation_and_ttm():
    facts = [
        F("revenue_from_operations", 100, date(2024, 6, 30), "Q"),
        F("revenue_from_operations", 210, date(2024, 9, 30), "H"),     # Q2 = 210 - 100 = 110
        F("revenue_from_operations", 330, date(2024, 12, 31), "9M"),   # Q3 = 330 - 210 = 120
        F("revenue_from_operations", 460, date(2025, 3, 31), "FY"),    # Q4 = 460 - 330 = 130
        F("revenue_from_operations", 120, date(2025, 6, 30), "Q"),
        F("revenue_from_operations", 250, date(2025, 9, 30), "H"),     # Q2 = 130
    ]
    fd = FinData(facts)
    assert fd.quarter("revenue", date(2024, 9, 30)).value == 110
    assert fd.quarter("revenue", date(2024, 12, 31)).value == 120
    q4 = fd.quarter("revenue", date(2025, 3, 31))
    assert (q4.value, q4.how) == (130, "FY - 9M")
    assert fd.quarter_ends() == [date(2024, 6, 30), date(2024, 9, 30), date(2024, 12, 31), date(2025, 3, 31),
                                 date(2025, 6, 30), date(2025, 9, 30)]
    # TTM to Sep-2025 = 120 + 130 + 130 + 120 = 500
    assert fd.ttm("revenue", date(2025, 9, 30)).value == 500
    assert fd.ttm("revenue", date(2025, 3, 31)).value == 460  # filed FY


def test_capex_with_minus_sign_is_still_an_outflow():
    # Sansera files its purchases of fixed assets with a minus sign
    facts = [F("cash_from_operations", 655, FY26, "FY", "cf"), F("purchase_of_ppe", -511, FY26, "FY", "cf"),
             F("purchase_of_intangibles", -1, FY26, "FY", "cf")]
    fd = FinData(facts)
    assert fd.get("capex", "FY", FY26) == 512
    assert fd.get("fcf", "FY", FY26) == 143  # 655 - 512


def test_ttm_from_half_year_cash_flows():
    facts = [F("cash_from_operations", 40, date(2025, 9, 30), "H", "cf"),
             F("cash_from_operations", 100, date(2026, 3, 31), "FY", "cf"),
             F("cash_from_operations", 70, date(2026, 9, 30), "H", "cf")]
    v = FinData(facts).ttm("cash_from_operations", date(2026, 9, 30))
    assert (v.value, v.how) == (130, "H + FY(prev) - H(prev)")  # 70 + 100 - 40


def test_basis_choice_prefers_consolidated():
    facts = [F("revenue_from_operations", 1, FY26, "FY", basis="standalone"),
             F("revenue_from_operations", 2, FY26, "FY", basis="consolidated")]
    assert FinData(facts).basis == "consolidated"


def test_growth_and_cagr_sign_handling():
    assert cagr(100, 133.1, 3)[0] == pytest.approx(10.0)
    assert cagr(-5, 10, 3) == (None, "CAGR undefined: start or end value is zero or negative")
    assert growth(-50, -100)[0] == pytest.approx(50.0)  # loss halved = +50 %
    assert growth(10, 0) == (None, "zero base")


def test_growth_metrics():
    facts = [F("revenue_from_operations", 130, date(2025, 3, 31), "Q"), F("revenue_from_operations", 150, FY26, "Q"),
             F("revenue_from_operations", 140, date(2025, 12, 31), "Q"),
             F("profit_after_tax", 10, date(2025, 3, 31), "Q"), F("profit_after_tax", 12, FY26, "Q"),
             F("revenue_from_operations", 1000, FY26, "FY"), F("revenue_from_operations", 751.315, date(2023, 3, 31), "FY")]
    g = by_name(compute_growth(FinData(facts), ISIN))
    assert g["revenue_yoy_q"].value == pytest.approx(15.384615)  # 150 / 130 - 1
    assert g["pat_yoy_q"].value == pytest.approx(20.0)
    assert g["revenue_qoq"].value == pytest.approx(7.142857)  # 150 / 140 - 1
    assert g["revenue_cagr_3y"].value == pytest.approx(10.0, abs=1e-3)  # (1000 / 751.315)^(1/3) - 1
    assert g["revenue_cagr_5y"].value is None and "reason" in g["revenue_cagr_5y"].meta


# --------------------------------------------------------------------------- ratios


def corporate_year() -> list[dict]:
    pl = {"revenue_from_operations": 1000, "other_income": 20, "total_income": 1020, "total_expenses": 850,
          "finance_costs": 30, "depreciation_amortisation": 50, "cost_of_materials_consumed": 600,
          "profit_before_exceptional_items": 170, "profit_before_tax": 170, "total_tax": 40,
          "profit_after_tax": 130, "employee_benefit_expense": 100, "other_expenses": 70,
          "paid_up_equity_capital": 1000, "face_value_per_share": 10}
    bs = {"total_assets": 2000, "total_equity": 1000, "equity_attributable_owners": 1000,
          "non_current_borrowings": 300, "current_borrowings": 100, "trade_receivables": 200, "inventories": 150,
          "trade_payables": 120, "cash_and_equivalents": 50, "current_assets": 800, "current_liabilities": 400,
          "total_liabilities": 1000, "property_plant_equipment": 900, "other_equity": 900}
    cf = {"cash_from_operations": 150, "purchase_of_ppe": 60}
    return ([F(k, v, FY26, "FY") for k, v in pl.items()] + [F(k, v, FY26, "I", "bs") for k, v in bs.items()]
            + [F(k, v, FY26, "FY", "cf") for k, v in cf.items()])


def test_corporate_ratios():
    r = by_name(compute_ratios(FinData(corporate_year()), ISIN))
    assert r["ebitda_margin_ttm"].value == pytest.approx(23.0)      # (1000 - (850 - 30 - 50)) / 1000
    assert r["gross_margin_ttm"].value == pytest.approx(40.0)       # (1000 - 600) / 1000
    assert r["pat_margin_ttm"].value == pytest.approx(13.0)
    assert r["roe"].value == pytest.approx(13.0) and r["roe"].meta["avg"] == "closing"  # 130 / 1000
    assert r["roce"].value == pytest.approx(14.285714)              # (170 + 30) / (1000 + 400)
    assert r["roa"].value == pytest.approx(6.5)
    assert r["debt_to_equity"].value == pytest.approx(0.4)
    assert r["net_debt"].value == pytest.approx(350)                # 400 - 50
    assert r["interest_coverage"].value == pytest.approx(6.666667)  # 200 / 30
    assert r["receivable_days"].value == pytest.approx(73.0)        # 200 / 1000 * 365
    assert r["inventory_days"].value == pytest.approx(91.25)        # 150 / 600 * 365
    assert r["payable_days"].value == pytest.approx(73.0)
    assert r["cash_conversion_cycle"].value == pytest.approx(91.25)
    assert r["other_income_share_pbt"].value == pytest.approx(11.764706)  # 20 / 170
    assert r["effective_tax_rate"].value == pytest.approx(23.529412)      # 40 / 170
    assert r["cfo_to_ebitda"].value == pytest.approx(150 / 230)
    assert r["fcf"].value == pytest.approx(90)                      # 150 - 60
    assert r["capex_to_sales"].value == pytest.approx(6.0)
    assert r["roce_3y_avg"].value is None and "3 fiscal years" in r["roce_3y_avg"].meta["reason"]


def test_nbfc_ratios():
    facts = [F("interest_earned", 120, FY26, "FY"), F("finance_costs", 70, FY26, "FY"),
             F("revenue_from_operations", 125, FY26, "FY"), F("fees_commission_income", 5, FY26, "FY"),
             F("employee_benefit_expense", 8, FY26, "FY"), F("other_expenses", 4, FY26, "FY"),
             F("impairment_financial_instruments", 10, FY26, "FY"), F("profit_after_tax", 25, FY26, "FY"),
             F("loans", 1000, FY26, "I", "bs"), F("loans", 800, date(2025, 3, 31), "I", "bs"),
             F("total_assets", 1100, FY26, "I", "bs"), F("total_equity", 200, FY26, "I", "bs"),
             F("borrowings", 700, FY26, "I", "bs"), F("debt_securities", 150, FY26, "I", "bs")]
    r = by_name(compute_ratios(FinData(facts, template="nbfc"), ISIN))
    assert r["nim_proxy"].value == pytest.approx(50 / 900 * 100)   # (120 - 70) / avg(1000, 800)
    assert r["credit_cost"].value == pytest.approx(10 / 900 * 100)
    assert r["cost_to_income"].value == pytest.approx(12 / 55 * 100)  # opex 8+4 / (50 + 5)
    assert r["loan_growth_yoy"].value == pytest.approx(25.0)
    assert r["debt_to_equity"].value == pytest.approx(4.25)         # (700 + 150) / 200
    assert "roce" not in r and "ebitda_margin_ttm" not in r


# --------------------------------------------------------------------------- forensic

CUR = {"pat": 130, "cfo": 150, "total_assets": 2000, "lt_debt": 300, "current_assets": 800,
       "current_liabilities": 400, "shares": 110, "revenue": 1000, "cogs": 600, "receivables": 200, "ppe": 900,
       "depreciation": 50, "sga": 170, "investments": 0, "total_liabilities": 1000, "equity": 1000,
       "retained_earnings": 900, "ebit": 200}
PREV = {"pat": 100, "cfo": 80, "total_assets": 1900, "lt_debt": 350, "current_assets": 700,
        "current_liabilities": 400, "shares": 100, "revenue": 900, "cogs": 560}


def test_piotroski():
    score, meta = piotroski(CUR, PREV)
    assert score == 8  # all tests pass except "no dilution" (shares 100 -> 110)
    assert meta["tests"]["no_dilution"] is False
    assert piotroski(CUR, {**PREV, "cfo": None})[0] is None


def test_beneish_all_indices_one():
    # identical years: every index = 1, TATA = (130 - 150) / 2000 = -0.01
    # M = -4.84 + 0.92 + 0.528 + 0.404 + 0.892 + 0.115 - 0.172 - 0.327 + 4.679 * -0.01 = -2.52679
    m, meta = beneish(CUR, dict(CUR))
    assert m == pytest.approx(-2.52679)
    assert meta["components"]["dsri"] == 1.0
    none, why = beneish(CUR, {"revenue": 900})
    assert none is None and why["reason"] == "insufficient data"


def test_altman_and_sloan():
    z, meta = altman_z2(CUR)
    # 3.25 + 6.56*0.2 + 3.26*0.45 + 6.72*0.1 + 1.05*1.0 = 7.751
    assert z == pytest.approx(7.751) and meta["zone"] == "safe"
    s, _ = sloan_accruals(CUR, PREV)
    assert s == pytest.approx(-20 / 1950)  # (130 - 150) / avg(2000, 1900)


# --------------------------------------------------------------------------- valuation


def test_dcf_and_reverse_dcf():
    # perpetuity check: base 100, no growth, r = 10 %, 1 year + terminal at 0 % = 100 / 0.1 = 1000
    assert dcf_value(100, 0.0, 0.10, 0.0, 1) == pytest.approx(1000.0)
    target = dcf_value(100, 0.15, 0.12, 0.05, 10)
    assert reverse_dcf(target, 100) == pytest.approx(0.15, abs=1e-6)
    assert reverse_dcf(1000, -5) is None


def test_own_history_percentile():
    assert own_history_percentile(15, [10, 12, 14, 16, 18, 20, 22, 24]) == pytest.approx(37.5)
    assert own_history_percentile(15, [10, 12]) is None


def test_valuation_metrics():
    v = by_name(compute_valuation(FinData(corporate_year()), ISIN, 50.0, date(2026, 6, 1), shares=100))
    assert v["market_cap"].value == pytest.approx(5000)
    assert v["pe_ttm"].value == pytest.approx(5000 / 130)
    assert v["pb"].value == pytest.approx(5.0)
    assert v["ev"].value == pytest.approx(5350)              # 5000 + 400 - 50
    assert v["ev_ebitda"].value == pytest.approx(5350 / 230)
    assert v["fcf_yield"].value == pytest.approx(1.8)        # 90 / 5000
    assert v["implied_growth"].meta["base"] == "fcf"
    none = by_name(compute_valuation(FinData(corporate_year()), ISIN, None, None))
    assert none["pe_ttm"].value is None and none["pe_ttm"].meta["reason"] == "no price data"


def test_own_pe_history_is_correct_across_a_share_split():
    ends = [date(y, mo, d) for y in (2023, 2024, 2025) for mo, d in ((3, 31), (6, 30), (9, 30), (12, 31))]
    facts, prices = [], []
    for i, qe in enumerate(ends):
        after = i >= 8  # 1:2 split: face value 10 -> 5, price 100 -> 50, the P/E stays the same
        for k, v in {"revenue_from_operations": 1000, "profit_after_tax": 100, "paid_up_equity_capital": 1000,
                     "face_value_per_share": 5 if after else 10}.items():
            facts.append(F(k, v, qe, "Q"))
        prices.append((qe, 50.0 if after else 100.0))
    r = by_name(compute_valuation(FinData(facts), ISIN, 50.0, ends[-1], shares=200, price_history=prices))
    assert r["pe_ttm"].value == pytest.approx(25.0)          # 50 x 200 / 400
    assert r["pe_vs_own_history"].meta["points"] == 9
    assert r["pe_vs_own_history"].value == pytest.approx(50.0)  # all nine past values are equal to today


# --------------------------------------------------------------------------- ownership and peers


def test_ownership_changes_and_pledge():
    def sh(d, cat, pct):
        return ShareholdingRecord(isin=ISIN, period_end=d, category=cat, pct=pct)

    a, b = date(2025, 9, 30), date(2026, 9, 30)
    holdings = [sh(a, "promoter", 50.0), sh(a, "fii", 10.0), sh(a, "dii", 8.0),
                sh(b, "promoter", 48.5), sh(b, "fii", 12.0), sh(b, "dii", 9.0)]
    pledges = [PledgeRecord(isin=ISIN, as_of=d, pledged_pct_of_promoter=p, pledged_pct_of_total=p / 2)
               for d, p in ((date(2026, 3, 31), 5.0), (date(2026, 6, 30), 6.0), (b, 7.0))]
    o = by_name(compute_ownership(ISIN, holdings, pledges))
    assert o["promoter_holding_change_4q"].value == pytest.approx(-1.5)
    assert o["institutional_change_4q"].value == pytest.approx(3.0)
    assert o["pledge_pct"].value == 7.0 and o["pledge_rising_quarters"].value == 2.0


def test_peer_percentile_falls_back_to_industry():
    values = {"A": 10.0, "B": 20.0, "C": 30.0, "D": 40.0, "E": None}
    groups = {k: {"industry_basic": "b1" if k in "AB" else "b2", "industry": "i1", "industry_sector": "s1"}
              for k in values}
    res = peer_percentiles(values, groups, min_peers=3)
    assert res["A"].level == "industry" and res["A"].n == 4
    assert res["A"].percentile == pytest.approx(12.5)   # (0 + 0.5) / 4
    assert res["D"].percentile == pytest.approx(87.5)
    assert res["E"].percentile is None


def test_zero_owner_profit_is_treated_as_missing():
    facts = [F("profit_after_tax", 50, FY26, "Q"), F("profit_attributable_owners", 0, FY26, "Q"),
             F("profit_after_tax", 0, date(2025, 12, 31), "Q"), F("profit_attributable_owners", 0, date(2025, 12, 31), "Q")]
    fd = FinData(facts)
    assert fd.get("pat_owners", "Q", FY26) == 50
    assert fd.get("pat_owners", "Q", date(2025, 12, 31)) == 0
