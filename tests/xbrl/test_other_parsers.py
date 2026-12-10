"""Shareholding, governance and validation tests.

INOXWIND shareholding (30-Sep-2026): NSE shareholding-pattern list shows promoter and promoter
group 44.18 % and public 55.82 % (api/corporate-share-holdings-master, fields pr_and_prgrp /
public_val). Pledge: 7,16,74,000 promoter shares pledged of 76,35,13,104 = 9.39 % of promoter
holding, 4.15 % of 1,72,82,37,822 total shares.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from stockintel.core.contracts import FinancialFactRecord
from stockintel.xbrl.governance import parse_governance
from stockintel.xbrl.service import GOVERNANCE, RESULTS, SHAREHOLDING, detect_kind, parse_and_save
from stockintel.xbrl.shareholding import parse_shareholding
from stockintel.xbrl.validate import validate_facts
from tests.conftest import fixture_path

SHP = fixture_path("xbrl", "inoxwind_shareholding_2026-09-30.xml")
GOV = fixture_path("xbrl", "canfinhome_governance_2026-06-30.xml")


def test_shareholding_categories_and_pledge():
    r = parse_shareholding(SHP)
    assert r.isin == "INE066P01011" and r.period_end == date(2026, 9, 30)
    assert r.pct("promoter") == 44.18
    assert r.pct("public") == 55.82
    assert r.pct("fii") == 12.17 and r.pct("dii") == 9.8 and r.pct("mutual_funds") == 9.06
    assert r.pct("total") == 100.0
    total = next(x for x in r.records if x.category == "total")
    assert total.shares == 1728237822
    assert r.pledge is not None
    assert r.pledge.pledged_pct_of_promoter == 9.39
    assert r.pledge.pledged_pct_of_total == 4.15
    assert abs(71674000 / 763513104 * 100 - 9.39) < 0.01


def test_governance_board():
    roles = parse_governance(GOV)
    by_din = {}
    for r in roles:
        by_din.setdefault(r.person.din, []).append(r.role)
    assert len(by_din) == 8
    assert by_din["02599310"] == ["independent_director"]
    assert set(by_din["10054487"]) == {"director", "md", "ceo"}
    assert "chairman" in by_din["09690464"]
    assert sum(1 for r in roles if r.role == "independent_director") == 5
    assert all(r.isin == "INE477A01020" for r in roles)
    assert all("birth_year" in r.person.profile and "******" not in str(r.person.profile) for r in roles)


def test_detect_kind():
    assert detect_kind(SHP.read_bytes()) == SHAREHOLDING
    assert detect_kind(GOV.read_bytes()) == GOVERNANCE
    assert detect_kind(fixture_path("xbrl", "canfinhome_results_2026-06-30.xml").read_bytes()) == RESULTS


def test_parse_without_saving():
    s = parse_and_save(fixture_path("xbrl", "canfinhome_results_2026-06-30.xml"), save=False)
    assert s.kind == RESULTS and s.template == "nbfc" and s.facts > 40 and s.saved == 0


def _f(item: str, value: str, pt: str = "Q", stmt: str = "pl") -> FinancialFactRecord:
    return FinancialFactRecord(isin="INE000XBRL01", period_end=date(2026, 6, 30), period_type=pt, basis="standalone",
                               statement=stmt, line_item=item, value=Decimal(value))


def test_validation_finds_broken_identity():
    good = [_f("revenue_from_operations", "1000000000"), _f("other_income", "50000000"),
            _f("total_income", "1050000000"), _f("total_expenses", "800000000"),
            _f("profit_before_exceptional_items", "250000000"), _f("exceptional_items", "-20000000"),
            _f("profit_before_tax", "230000000"), _f("current_tax", "60000000"), _f("deferred_tax", "-2000000"),
            _f("total_tax", "58000000"), _f("profit_after_tax", "172000000")]
    assert validate_facts(good) == []
    bad = [*good[:2], _f("total_income", "1200000000")]
    issues = validate_facts(bad)
    assert [i.check for i in issues] == ["total_income"]
    assert issues[0].expected == Decimal("1050000000")
    bs = [_f("total_assets", "500", "I", "bs"), _f("total_equity_and_liabilities", "500", "I", "bs"),
          _f("total_equity", "300", "I", "bs"), _f("total_liabilities", "200", "I", "bs")]
    assert validate_facts(bs) == []
