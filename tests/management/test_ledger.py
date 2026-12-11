from __future__ import annotations

from datetime import date

import pytest

from stockintel.analytics.guidance_ledger import (
    LaterDoc,
    LedgerConfig,
    LedgerItem,
    hit_rate,
    hit_rate_metric,
    ledger_summary,
    resolve_items,
)
from stockintel.analytics.timeseries import FinData

CR = 1e7
FY26, FY27, FY28 = date(2026, 3, 31), date(2027, 3, 31), date(2028, 3, 31)
AS_OF = date(2027, 7, 1)  # FY27 results are out


def _fact(item: str, end: date, value: float, ptype: str = "FY", statement: str = "pl") -> dict:
    return {"period_end": end, "period_type": ptype, "basis": "consolidated", "statement": statement,
            "line_item": item, "dimension": "", "value": value, "unit": "INR"}


@pytest.fixture
def fd() -> FinData:
    facts = []
    for end, rev, exp, pat in ((FY26, 1000, 880, 70), (FY27, 1150, 1000, 90)):
        facts += [_fact("revenue_from_operations", end, rev * CR), _fact("total_expenses", end, exp * CR),
                  _fact("finance_costs", end, 10 * CR), _fact("depreciation_amortisation", end, 20 * CR),
                  _fact("profit_after_tax", end, pat * CR), _fact("purchase_of_ppe", end, 60 * CR, statement="cf")]
    facts += [_fact("non_current_borrowings", date(2026, 9, 30), 300 * CR, "I", "bs"),
              _fact("non_current_borrowings", FY27, 150 * CR, "I", "bs")]
    return FinData(facts)


def item(i, metric, low=None, high=None, unit="pct", due=FY27, made=date(2026, 10, 20), text="", repeated=None):
    return LedgerItem(i, metric, text or f"{metric} target", low, high, unit, due, made, repeated_in=repeated or [],
                      quote=text or f"{metric} target")


def test_numeric_resolution(fd):
    items = [
        item(1, "revenue_growth", 15, 15),  # actual 15 % -> met
        item(2, "revenue_growth", 16, 18),  # 1 pp short -> partly
        item(3, "revenue_growth", 25, 25),  # 10 pp short -> missed
        item(4, "ebitda_margin", 22, 24),  # actual 180/1150 = 15.7 % -> missed
        item(5, "revenue", 1200, 1200, "inr_cr"),  # 1150 vs 1200: within 10 % -> partly
        item(6, "pat_margin", 7, 8),  # 90/1150 = 7.8 % -> met
        item(7, "capex", 50, 50, "inr_cr"),  # 60 crore spent -> met
        item(8, "debt_reduction", 100, 100, "inr_cr"),  # 300 -> 150 = 150 crore less -> met
        item(9, "revenue_growth", 20, 20, due=FY28),  # not due yet -> no resolution
        item(10, "revenue_growth", 20, 20, due=date(2026, 12, 31)),  # Q3 data missing, past the lag -> unverifiable
        item(11, "revenue", 50, 50, "pct"),  # wrong unit for an amount -> unverifiable
    ]
    res = resolve_items(items, fd, AS_OF)
    status = {k: v.status for k, v in res.items()}
    assert status == {1: "met", 2: "partly_met", 3: "missed", 4: "missed", 5: "partly_met", 6: "met", 7: "met",
                      8: "met", 10: "unverifiable", 11: "unverifiable"}
    assert res[1].actual == pytest.approx(15.0)
    assert res[4].actual == pytest.approx(100 * 180 / 1150, rel=1e-4)
    assert res[8].actual == pytest.approx(150.0)


def test_tolerance_is_configurable(fd):
    items = [item(1, "revenue_growth", 18, 18)]  # 3 pp short
    assert resolve_items(items, fd, AS_OF)[1].status == "missed"
    loose = LedgerConfig(pct_point_tolerance=5.0)
    assert resolve_items(items, fd, AS_OF, cfg=loose)[1].status == "partly_met"


def test_results_lag_keeps_pending(fd):
    early = date(2027, 2, 1)  # Q3 ended, results not yet due
    items = [item(1, "revenue_growth", 20, 20, due=date(2026, 12, 31))]
    assert resolve_items(items, fd, early) == {}


LATER = [
    LaterDoc(21, date(2027, 2, 10), "Q3 FY27 call",
             ["Chairman: Our new Sanand plant for gearboxes started commercial production in January 2027 "
              "and the ramp up of the Sanand plant is on track."]),
    LaterDoc(22, date(2027, 5, 15), "Q4 FY27 call", ["Chairman: Demand for gearboxes stays strong in all segments."]),
]


def test_text_target_met_with_evidence(fake_llm):
    it = item(1, "plant_commissioning", unit=None, text="new Sanand plant for gearboxes to start production by Q4")
    answer = {"checks": [{"status": "met", "summary": "Plant started.", "evidence": {
        "quote": "Our new Sanand plant for gearboxes started commercial production in January 2027", "page": 1}}]}
    res = resolve_items([it], None, AS_OF, later=LATER, llm=fake_llm(lambda _m: answer))
    assert res[1].status == "met" and res[1].document_id == 21
    assert res[1].evidence["page"] == 1


def test_text_target_bad_evidence_then_dropped(fake_llm):
    it = item(1, "plant_commissioning", unit=None, text="new Sanand plant for gearboxes to start production by Q4")
    fake = {"checks": [{"status": "met", "summary": "x", "evidence": {
        "quote": "the Sanand plant reached full capacity of 400 units per day", "page": 1}}]}
    res = resolve_items([it], None, AS_OF, later=LATER, llm=fake_llm(lambda _m: fake))
    assert res[1].status == "dropped"  # invented quote rejected; nothing else; not repeated


def test_text_target_repeated_is_unverifiable(fake_llm):
    it = item(1, "new_product", unit=None, text="launch of the new gearboxes range for Sanand plant",
              repeated=[{"document_id": 21, "made_on": "2027-02-10"}])
    res = resolve_items([it], None, AS_OF, later=LATER, llm=fake_llm(lambda _m: {"checks": []}))
    assert res[1].status == "unverifiable"


def test_text_target_without_llm_stays_pending():
    it = item(1, "plant_commissioning", unit=None, text="plant start by Q4")
    res = resolve_items([it], None, AS_OF, llm=None)
    assert res[1].status == "pending" and res[1].how == "needs LLM"


def test_guidance_without_period_is_due_after_four_quarters(fd):
    it = item(1, "revenue_growth", 10, 10, due=None, made=date(2026, 5, 10))  # FY26 Q4 call -> due Q4 FY27
    assert it.effective_due(LedgerConfig()) == FY27
    assert resolve_items([it], fd, AS_OF)[1].status == "met"


def test_hit_rate_and_summary():
    assert hit_rate(["met", "partly_met", "missed", "dropped", "unverifiable", "pending"]) == pytest.approx(37.5)
    assert hit_rate(["unverifiable"]) is None
    items = []
    for i, (due, st) in enumerate([(date(2026, 3, 31), "met"), (date(2026, 6, 30), "met"), (date(2026, 9, 30), "missed"),
                                   (date(2026, 12, 31), "missed"), (date(2027, 3, 31), "dropped")]):
        it = item(i, "revenue_growth", 10, 10, due=due)
        it.status = st
        items.append(it)
    s = ledger_summary(items)
    assert s["hit_rate"] == 40.0 and s["resolved"] == 5
    assert [t["hit_rate"] for t in s["trend"]] == [100.0, 100.0, 0.0, 0.0, 0.0]
    assert s["trend_slope"] < 0 and s["misses_in_last_6"] == 3
    rec = hit_rate_metric("INE0MGMT0001", items, FY27, "consolidated")
    assert rec.metric == "guidance_hit_rate" and rec.value == 40.0 and rec.period_type == "TTM"
    empty = hit_rate_metric("INE0MGMT0001", [], FY27, "consolidated")
    assert empty.value is None and empty.meta["reason"] == "no guidance found"
