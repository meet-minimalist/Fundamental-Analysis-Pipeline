from __future__ import annotations

from datetime import date

import pytest

from stockintel.analytics.capital_allocation import (
    capex_plans_vs_commissioning,
    compute_capital_allocation,
    rnd_by_year,
)
from stockintel.analytics.timeseries import FinData, facts_to_frame
from tests.business.conftest import fact, fin

CR = 1e7
FY24, FY25, FY26 = date(2024, 3, 31), date(2025, 3, 31), date(2026, 3, 31)


def _company() -> FinData:
    items: dict = {}
    # P&L (FY): revenue, expenses -> EBIT; owners' profit; employee cost; depreciation
    for e, rev, pbe, fin_cost, pat, emp, dep in [
        (FY24, 800.0, 90.0, 10.0, 70.0, 80.0, 20.0),
        (FY25, 1000.0, 130.0, 10.0, 100.0, 100.0, 25.0),
        (FY26, 1200.0, 170.0, 10.0, 125.0, 120.0, 30.0),
    ]:
        items |= {("revenue_from_operations", "FY", e): rev * CR, ("profit_before_exceptional_items", "FY", e): pbe * CR,
                  ("finance_costs", "FY", e): fin_cost * CR, ("profit_after_tax", "FY", e): pat * CR,
                  ("employee_benefit_expense", "FY", e): emp * CR, ("depreciation_amortisation", "FY", e): dep * CR}
    # cash flow FY26 (signs as filers use them: outflows sometimes negative)
    items |= {("cash_from_operations", "FY", FY26): 150.0 * CR, ("purchase_of_ppe", "FY", FY26): -60.0 * CR,
              ("purchase_of_intangibles", "FY", FY26): 0.0, ("dividends_paid", "FY", FY26): 25.0 * CR,
              ("repayments_of_borrowings", "FY", FY26): -40.0 * CR, ("proceeds_from_borrowings", "FY", FY26): 10.0 * CR,
              ("raw:PaymentsToAcquireOrRedeemEntitysShares", "FY", FY26): 15.0 * CR,
              ("raw:CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinessesClassifiedAsInvesting~8150f2cf",
               "FY", FY26): 30.0 * CR}
    items |= {("cash_from_operations", "FY", FY25): 120.0 * CR, ("purchase_of_ppe", "FY", FY25): 50.0 * CR,
              ("cash_from_operations", "FY", FY24): 80.0 * CR, ("purchase_of_ppe", "FY", FY24): 70.0 * CR}
    # balance sheet: equity and debt -> capital employed 500 (FY24), 560 (FY25), 700 (FY26)
    for e, eq, debt in [(FY24, 400.0, 100.0), (FY25, 470.0, 90.0), (FY26, 620.0, 80.0)]:
        items |= {("total_equity", "I", e): eq * CR, ("non_current_borrowings", "I", e): debt * CR}
    st = {"raw:PaymentsToAcquireOrRedeemEntitysShares": "other",
          "raw:CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinessesClassifiedAsInvesting~8150f2cf": "other"}
    return FinData(facts_to_frame(fin(items, st)))


def test_capital_allocation_hand_calculated():
    fd = _company()
    facts = [fact("capex", "rnd_expense", {"value_text": "Rs 18 crore", "kind": "total", "period_text": "FY26"},
                  FY26, page=40)]
    recs, summary = compute_capital_allocation(fd, "INE0BUSN0002", facts)
    by = {(r.metric, r.period_end): r for r in recs}
    assert by[("capex_to_cfo", FY26)].value == pytest.approx(60 / 150)
    assert by[("capex_to_depreciation", FY26)].value == pytest.approx(60 / 30)
    assert by[("dividend_payout", FY26)].value == pytest.approx(25 / 125 * 100)
    assert by[("employee_cost_to_revenue", FY26)].value == pytest.approx(120 / 1200 * 100)
    assert by[("rnd_to_revenue", FY26)].value == pytest.approx(18 / 1200 * 100)
    assert by[("rnd_to_revenue", FY25)].value is None
    assert "not disclosed" in by[("rnd_to_revenue", FY25)].meta["reason"]
    # uses FY26: capex 60 + acquisitions 30 + dividends 25 + buybacks 15 + net repayment (40 - 10) 30 = 160
    deployed = by[("cash_deployed_cr", FY26)]
    assert deployed.value == pytest.approx(160.0)
    assert deployed.meta["cash_use_mix"] == {"capex": 37.5, "acquisitions": 18.75, "dividends": 15.62,
                                             "buybacks": 9.38, "debt_repayment_net": 18.75}
    # 3 years: capex 70 + 50 + 60 = 180 / CFO 80 + 120 + 150 = 350
    assert by[("capex_to_cfo_3y", FY26)].value == pytest.approx(180 / 350)
    # incremental ROCE over 2 years (FY24 -> FY26): EBIT 100 -> 180, CE 500 -> 700  => 80 / 200 = 40%
    inc = by[("incremental_roce", FY26)]
    assert inc.value == pytest.approx(40.0)
    assert inc.meta["years"] == 2
    assert summary["years"][-1]["buybacks"] == 15.0


def test_negative_cfo_and_loss_year():
    items = {("revenue_from_operations", "FY", FY26): 100 * CR, ("profit_after_tax", "FY", FY26): -5 * CR,
             ("cash_from_operations", "FY", FY26): -10 * CR, ("purchase_of_ppe", "FY", FY26): 5 * CR,
             ("dividends_paid", "FY", FY26): 1 * CR}
    recs, _ = compute_capital_allocation(FinData(facts_to_frame(fin(items))), "INE0BUSN0002")
    by = {r.metric: r for r in recs}
    assert by["capex_to_cfo"].value is None and "negative" in by["capex_to_cfo"].meta["reason"]
    assert by["dividend_payout"].value is None and by["dividend_payout"].meta["reason"] == "loss year"
    assert by["incremental_roce"].value is None


def test_rnd_revenue_plus_capital():
    facts = [fact("capex", "rnd_expense", {"value_text": "Rs 10 crore", "kind": "revenue"}, FY26),
             fact("capex", "rnd_expense", {"value_text": "Rs 4 crore", "kind": "capital"}, FY26)]
    out = rnd_by_year(facts, [FY26])
    assert out[FY26]["value_cr"] == 14.0 and out[FY26]["kind"] == "revenue+capital"


def test_capex_plans_vs_commissioning():
    facts = [fact("capex", "capex_plan", {"purpose": "new hydroquinone plant at Kurkumbh", "value_text": "Rs 250 crore",
                                         "timeline_text": "by Q4 FY26"}),
             fact("capex", "capex_plan", {"purpose": "solar power plant", "timeline_text": "FY25"}),
             fact("capex", "capex_plan", {"purpose": "warehouse expansion", "timeline_text": "FY28"})]
    anns = [{"subject": "Commencement of commercial production of Hydroquinone (HQ) and Catechol by Clean Fino-Chem",
             "classified_tags": ["capacity_expansion"], "announced_at": None}]
    out = capex_plans_vs_commissioning(facts, anns, today=date(2026, 6, 1))
    assert [p["status"] for p in out] == ["commissioned", "overdue", "pending"]
    assert out[0]["value_cr"] == 250.0
