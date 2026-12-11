from __future__ import annotations

from datetime import date

import pytest

from stockintel.analytics.customers import (
    compute_customer_metrics,
    customer_concentration,
    export_share_from_segments,
    parse_n,
    parse_pct,
)
from stockintel.analytics.supply_chain import compute_supply_chain, imported_share, industry_import_mix
from stockintel.analytics.timeseries import FinData, facts_to_frame
from stockintel.core.contracts import IndustryStatRecord
from stockintel.markets.india.industry.tradestat import parse_import_table
from tests.business.conftest import FIXTURES, fact, fin

CR = 1e7
FY26 = date(2026, 3, 31)


def _fd(revenue_cr: float = 1000.0, rm_cr: float | None = None) -> FinData:
    items = {("revenue_from_operations", "FY", FY26): revenue_cr * CR}
    if rm_cr is not None:
        items[("cost_of_materials_consumed", "FY", FY26)] = rm_cr * CR
    return FinData(facts_to_frame(fin(items)))


def test_parse_pct_and_n():
    assert parse_pct("about 23.5% of revenue") == 23.5
    assert parse_pct("40 per cent") == 40.0
    assert parse_pct("no number") is None
    assert parse_n("top 5 customers") == 5
    assert parse_n("top ten customers") == 10


def test_concentration_ind_as_108_with_amounts():
    # Customer A: share written; Customer B: amount 150 crore of 1,000 crore revenue -> 15%
    facts = [fact("customers", "major_customer", {"name": "Customer A", "share_text": "18%"}, FY26),
             fact("customers", "major_customer", {"name": "Customer B", "amount_text": "Rs 150 crore"}, FY26),
             fact("customers", "major_customer", {"name": "small", "share_text": "4%"}, FY26),
             fact("customers", "top_customers_share", {"n_text": "top 5", "share_text": "55%"}, FY26)]
    v, meta = customer_concentration(facts, _fd(), FY26)
    assert v == pytest.approx(33.0)
    assert meta["method"] == "ind_as_108_sum" and len(meta["customers"]) == 2


def test_concentration_fallbacks():
    tops = [fact("customers", "top_customers_share", {"n_text": "top 10", "share_text": "62%"}),
            fact("customers", "top_customers_share", {"n_text": "top five", "share_text": "41%"})]
    assert customer_concentration(tops)[0] == 41.0
    assert customer_concentration(tops)[1] == {"method": "top_n", "n": 5, "page": 1}
    none = [fact("customers", "no_major_customer", {"text": "No single customer contributes 10% or more"})]
    assert customer_concentration(none) == (0.0, {"method": "no_customer_above_10pct",
                                                  "note": "upper bound: each customer is below 10% of revenue"})
    assert customer_concentration([]) == (None, {"reason": "not disclosed"})


def test_customer_metrics_export_share_from_amount():
    facts = [fact("customers", "geography_revenue", {"region": "Outside India", "amount_text": "Rs 250 crore"}, FY26),
             fact("customers", "government_share", {"share_text": "35%", "text": "PSU customers are 35%"}, FY26)]
    recs, summary = compute_customer_metrics("INE0BUSN0003", facts, _fd())
    by = {r.metric: r for r in recs}
    assert by["export_share"].value == pytest.approx(25.0)
    assert by["government_revenue_share"].value == 35.0
    assert by["customer_concentration"].value is None
    assert by["customer_concentration"].meta["reason"] == "not disclosed"


def test_export_share_from_xbrl_geographic_segments():
    rows = fin({("revenue_from_operations", "FY", FY26): 1000 * CR})
    for dim, v in (("India", 700.0), ("Outside India", 300.0)):
        rows.append({"period_end": FY26, "period_type": "FY", "basis": "consolidated", "statement": "segment",
                     "line_item": "segment_revenue", "dimension": dim, "value": v * CR, "unit": "INR"})
    share, end, meta = export_share_from_segments(FinData(facts_to_frame(rows)))
    assert share == pytest.approx(30.0) and end == FY26


def test_imported_share_rules():
    split = [fact("supply_chain", "consumption_split", {"imported_text": "Rs 300 crore", "indigenous_text": "Rs 700 crore"})]
    assert imported_share(split, None, FY26)[0] == pytest.approx(30.0)
    pct = [fact("supply_chain", "imported_share", {"share_text": "about 45%"})]
    assert imported_share(pct, None, FY26)[0] == 45.0
    cif = [fact("supply_chain", "import_value", {"what": "raw materials", "value_text": "Rs 120 crore",
                                                  "period_text": "FY26"}, FY26)]
    v, meta = imported_share(cif, _fd(rm_cr=600.0), FY26)
    assert v == pytest.approx(20.0) and meta["import_cr"] == 120.0
    assert imported_share([], None, FY26) == (None, {"reason": "not disclosed"})


def test_industry_import_mix_from_tradestat_sample():
    html = (FIXTURES / "tradestat_import_7403_2024.html").read_text(encoding="utf-8")
    recs = parse_import_table(html, hs_code="7403", industry_key="Cables - Electricals", description="refined copper")
    mix = industry_import_mix(recs, top=3)["7403"]
    assert mix["fy_end"] == "2025-03-31" and mix["total"] == pytest.approx(2386.62)
    top = mix["top_countries"][0]
    assert top["share_pct"] == pytest.approx(top["value"] / 2386.62 * 100, abs=0.01)
    recs2, summary = compute_supply_chain("INE0BUSN0003", [], None, recs, today=FY26)
    assert summary["suppliers"] == "not disclosed"
    assert recs2[0].metric == "imported_raw_material_share" and recs2[0].value is None


def test_tradestat_parser_rows():
    html = (FIXTURES / "tradestat_import_7403_2024.html").read_text(encoding="utf-8")
    recs = parse_import_table(html, hs_code="7403", industry_key="Cables - Electricals")
    assert all(isinstance(r, IndustryStatRecord) for r in recs)
    by = {(r.metric, r.period_end): r for r in recs}
    assert by[("import_hs7403_total", date(2024, 3, 31))].value == pytest.approx(3063.07)
    assert by[("import_hs7403_total", date(2025, 3, 31))].meta["growth_pct"] == pytest.approx(-22.08)
    assert by[("import_hs7403_china_p_rp", date(2024, 3, 31))].value == pytest.approx(53.05)
    assert by[("import_hs7403_share_of_india", date(2025, 3, 31))].unit == "pct"
    assert not any("india_s_total" in r.metric for r in recs)
    assert len({(r.metric, r.period_end) for r in recs}) == len(recs)  # unique keys
