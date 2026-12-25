"""Results XBRL parser tests on real exchange files (tests/fixtures/xbrl).

Cross-check sources for the asserted numbers:
* FINCABLES Q2 FY27 consolidated (quarter ended 30-Sep-2026): revenue Rs 2,269.33 cr, PAT Rs 272.92 cr,
  EPS 17.85, electrical cables segment about Rs 1,960 cr, total income Rs 2,302.74 cr - published
  results as reported by univest.in ("Finolex Cables Q2 results FY27 PAT 273 crore"),
  multibagg.ai and kotakneo.com (Q2 FY2026-27 results page).
* CANFINHOME Q2 FY26 (30-Sep-2025): company's "Outcome of Board Meeting" PDF of 18-Oct-2025
  (nsearchives.nseindia.com/corporate/CANFINHOME_18102025190204_Intimation_Outcome_of_Q2_fy26.pdf),
  figures in Rs lakh: interest income 1,04,316.50; PBT 33,157.67; PAT 25,142.82; H1 PAT 47,530.15;
  EPS 18.88; loans 39,07,829.29; total assets 41,75,486.49.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from stockintel.xbrl import taxonomy
from stockintel.xbrl.parser import XbrlParseError, parse_instance, parse_results
from tests.conftest import fixture_path

FIN_Q2 = fixture_path("xbrl", "fincables_results_2026-09-30_consolidated.xml")
FIN_FY = fixture_path("xbrl", "fincables_results_2026-03-31_consolidated.xml")
CFH_Q2 = fixture_path("xbrl", "canfinhome_results_2025-09-30.xml")
CFH_Q1 = fixture_path("xbrl", "canfinhome_results_2026-06-30.xml")
CFH_OLD = fixture_path("xbrl", "canfinhome_results_2024-12-31_oldformat.xml")
CSB = fixture_path("xbrl", "csbbank_results_2026-09-30.xml")

Q2_26 = date(2026, 9, 30)


def test_corporate_consolidated_quarter_matches_published_results():
    r = parse_results(FIN_Q2)
    assert (r.isin, r.symbol, r.template, r.basis) == ("INE235A01022", "FINCABLES", "corporate", "consolidated")
    assert r.value("revenue_from_operations", Q2_26, "Q") == Decimal("22693300000")  # Rs 2,269.33 cr
    assert r.value("profit_after_tax", Q2_26, "Q") == Decimal("2729200000")  # Rs 272.92 cr
    assert r.value("total_income", Q2_26, "Q") == Decimal("23027400000")  # Rs 2,302.74 cr
    assert r.value("eps_basic", Q2_26, "Q") == Decimal("17.85")
    assert r.value("exceptional_items", Q2_26, "Q") == Decimal("352600000")
    # half year (H1 FY27) in the same file
    assert r.value("revenue_from_operations", Q2_26, "H") == Decimal("42824800000")
    assert r.value("profit_after_tax", Q2_26, "H") == Decimal("5219600000")
    assert not r.warnings  # all identity checks pass


def test_units_and_per_share():
    r = parse_results(FIN_Q2)
    eps = next(f for f in r.facts if f.line_item == "eps_basic" and f.period_type == "Q")
    rev = next(f for f in r.facts if f.line_item == "revenue_from_operations" and f.period_type == "Q")
    assert eps.unit == "INR/share" and rev.unit == "INR"
    assert rev.source_concept == "RevenueFromOperations" and rev.is_audited is False


def test_segments_have_names():
    r = parse_results(FIN_Q2)
    seg = {f.dimension: f.value for f in r.facts
           if f.line_item == "segment_revenue" and f.period_type == "Q" and f.statement == "segment"}
    assert seg["Electrical cables"] == Decimal("19600800000")  # about Rs 1,960 cr
    assert seg["Communication cables"] == Decimal("2297000000")
    assert seg[""] == Decimal("23264700000")  # total before inter-segment elimination
    assets = {f.dimension: f.value for f in r.facts if f.line_item == "segment_assets"}
    assert assets["Copper rods"] == Decimal("1602400000")
    assert all(f.period_type == "I" for f in r.facts if f.line_item == "segment_assets")


def test_half_year_balance_sheet_and_cash_flow():
    r = parse_results(FIN_Q2)
    assert r.value("total_assets", Q2_26, "I") == Decimal("76091800000")
    assert r.value("total_equity", Q2_26, "I") == Decimal("64839800000")
    assert r.value("total_liabilities", Q2_26, "I") == Decimal("11252000000")
    assert r.value("trade_receivables", Q2_26, "I") == Decimal("4506500000")
    assert r.value("purchase_of_ppe", Q2_26, "H") is not None
    assert {f.period_type for f in r.facts if f.statement == "cf" and f.dimension == ""} <= {"H", "I"}


def test_annual_file_has_quarter_and_full_year():
    r = parse_results(FIN_FY)
    fy = date(2026, 3, 31)
    assert r.value("revenue_from_operations", fy, "Q") == Decimal("19510800000")
    assert r.value("revenue_from_operations", fy, "FY") == Decimal("63210100000")
    assert r.value("profit_after_tax", fy, "FY") == Decimal("7137200000")
    assert r.value("cash_from_operations", fy, "FY") == Decimal("490800000")
    assert r.value("total_assets", fy, "I") == Decimal("69899600000")
    assert all(f.is_audited for f in r.facts if f.period_type in ("Q", "FY") and f.statement == "pl")


def test_nbfc_matches_company_pdf():
    r = parse_results(CFH_Q2)
    q = date(2025, 9, 30)
    assert (r.template, r.basis, r.isin) == ("nbfc", "standalone", "INE477A01020")
    assert r.value("interest_earned", q, "Q") == Decimal("10431650000")  # 1,04,316.50 lakh
    assert r.value("profit_before_tax", q, "Q") == Decimal("3315768000")  # 33,157.67 lakh (rounded)
    assert r.value("profit_after_tax", q, "Q") == Decimal("2514283000")  # 25,142.82 lakh (rounded)
    assert r.value("profit_after_tax", q, "H") == Decimal("4753015000")  # 47,530.15 lakh
    assert r.value("eps_basic", q, "Q") == Decimal("18.88")
    assert r.value("loans", q, "I") == Decimal("390782929000")  # 39,07,829.29 lakh
    assert r.value("total_assets", q, "I") == Decimal("417548649000")  # 41,75,486.49 lakh
    assert r.value("impairment_financial_instruments", q, "Q") is not None
    assert not [w for w in r.warnings if w.startswith("Check")]


def test_quarterly_only_file():
    r = parse_results(CFH_Q1)
    assert {pt for _, pt in r.periods} == {"Q"}
    assert r.value("profit_after_tax", date(2026, 6, 30), "Q") == Decimal("2678209000")
    assert r.meta["rounding"] == "Lakhs" and r.meta["reporting_quarter"] == "First quarter"


def test_old_bse_format_periods_from_text_facts():
    with pytest.raises(XbrlParseError):  # old format has no ISIN element
        parse_results(CFH_OLD)
    r = parse_results(CFH_OLD, isin="INE477A01020", source_url="https://x/NBFC_INDAS_117373.xml")
    d = date(2024, 12, 31)
    assert r.template == "nbfc"
    assert r.value("profit_after_tax", d, "Q") == Decimal("2121202000.00")
    assert r.value("profit_after_tax", d, "9M") == Decimal("6232504000.00")
    nine = next(f for f in r.facts if f.line_item == "revenue_from_operations" and f.period_type == "9M")
    assert nine.period_start == date(2024, 4, 1)
    # the balance-sheet block of a Q3 filing is all zero: dropped, not stored as zeros
    assert not [f for f in r.facts if f.statement == "bs"]
    assert any("all-zero bs" in w for w in r.warnings)
    # other-expense details keep their description as dimension
    dims = {f.dimension for f in r.facts if f.line_item == "other_expenses" and f.dimension}
    assert "Corporate Social Responsibility Expenses" in dims


def test_bank_template():
    r = parse_results(CSB)
    q = date(2026, 9, 30)
    assert r.template == "bank"
    assert r.value("interest_expended", q, "Q") is not None
    assert r.value("gross_npa_pct", q, "Q") == Decimal("0.0158")
    assert r.value("loans", q, "I") == Decimal("418516200000")  # advances
    assert r.value("total_assets", q, "I") == Decimal("605611200000")
    assert r.value("other_equity", q, "I") == Decimal("50329300000")  # reserves and surplus
    assert not [w for w in r.warnings if w.startswith("Check")]


def test_unknown_concepts_kept_as_raw():
    r = parse_results(FIN_Q2)
    raw = [f for f in r.facts if f.line_item.startswith("raw:")]
    assert raw and all(f.statement == "other" for f in raw)
    assert all(len(f.line_item) <= 96 for f in r.facts)


def test_database_key_is_unique():
    for path in (FIN_Q2, FIN_FY, CFH_Q2, CSB):
        r = parse_results(path)
        keys = [(f.period_end, f.period_type, f.basis, f.statement, f.line_item, f.dimension) for f in r.facts]
        assert len(keys) == len(set(keys))


def test_inline_xbrl_scale_and_sign():
    doc = b"""<html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
      xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:in-capmkt="http://www.sebi.gov.in/xbrl/in-capmkt"
      xmlns:iso4217="http://www.xbrl.org/2003/iso4217"><body><ix:header><ix:resources>
      <xbrli:context id="D"><xbrli:entity><xbrli:identifier scheme="s">X</xbrli:identifier></xbrli:entity>
      <xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate><xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period></xbrli:context>
      <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit></ix:resources></ix:header>
      <ix:nonFraction name="in-capmkt:RevenueFromOperations" contextRef="D" unitRef="INR" decimals="-5" scale="5">1,234.56</ix:nonFraction>
      <ix:nonFraction name="in-capmkt:ExceptionalItemsBeforeTax" contextRef="D" unitRef="INR" scale="5" sign="-">10</ix:nonFraction>
      <ix:nonNumeric name="in-capmkt:ISIN" contextRef="D">INE000XBRL01</ix:nonNumeric>
      <ix:nonNumeric name="in-capmkt:NatureOfReportStandaloneConsolidated" contextRef="D">Standalone</ix:nonNumeric>
      </body></html>"""
    inst = parse_instance(doc)
    assert inst.inline
    r = parse_results(doc)
    assert r.value("revenue_from_operations", date(2026, 6, 30), "Q") == Decimal("123456000")
    assert r.value("exceptional_items", date(2026, 6, 30), "Q") == Decimal("-1000000")


def test_template_detection_rules():
    assert taxonomy.detect_template(["http://www.sebi.gov.in/xbrl/IntegratedFinance_NBFC/2026"]) == "nbfc"
    assert taxonomy.detect_template([], source_name="BANKING_123.xml") == "bank"
    assert taxonomy.detect_template([], {"InterestExpended", "GrossNonPerformingAssets"}) == "bank"
    assert taxonomy.detect_template([], {"RevenueFromOperations"}) == "corporate"
    assert taxonomy.lookup("SomethingNew").line_item == "raw:SomethingNew"


def test_old_nse_file_with_undefined_contexts():
    """Files up to about 2023 refer to OneD / FourD / OneI without a definition; the dates are facts."""
    def fact(name, ctx, value, unit=' unitRef="INR" decimals="0"'):
        return f'<b:{name} contextRef="{ctx}"{unit}>{value}</b:{name}>'
    xml = ('<x:xbrl xmlns:x="http://www.xbrl.org/2003/instance" xmlns:i="http://www.xbrl.org/2003/iso4217" '
           'xmlns:b="http://www.bseindia.com/xbrl/fin/2020-03-31/in-bse-fin">'
           '<x:unit id="INR"><x:measure>i:INR</x:measure></x:unit>'
           + fact("DateOfStartOfReportingPeriod", "OneD", "2022-01-01", "")
           + fact("DateOfEndOfReportingPeriod", "OneD", "2022-03-31", "")
           + fact("DateOfStartOfReportingPeriod", "FourD", "2021-04-01", "")
           + fact("DateOfEndOfReportingPeriod", "FourD", "2022-03-31", "")
           + fact("NatureOfReportStandaloneConsolidated", "OneD", "Standalone", "")
           + fact("RevenueFromOperations", "OneD", 100) + fact("RevenueFromOperations", "FourD", 400)
           + fact("Assets", "OneI", 900) + "</x:xbrl>")
    r = parse_results(xml.encode(), isin="INE248A01017")
    got = {(f.line_item, f.period_type, f.period_end): float(f.value) for f in r.facts}
    end = date(2022, 3, 31)
    assert got[("revenue_from_operations", "Q", end)] == 100
    assert got[("revenue_from_operations", "FY", end)] == 400
    assert got[("total_assets", "I", end)] == 900
