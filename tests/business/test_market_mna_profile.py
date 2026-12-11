from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from stockintel.analytics.business_profile import compute_business_profile, segment_mix
from stockintel.analytics.market_share import (
    compute_market_share,
    peer_group_key,
    share_change_4q,
    share_series,
)
from stockintel.analytics.mna import compute_mna, deals_from_announcements, merge_deals, parse_counterparty
from stockintel.analytics.timeseries import FinData, facts_to_frame
from stockintel.markets.india.industry import amfi_aum, industries_with_data, ppac
from tests.business.conftest import FIXTURES, fact, fin

CR = 1e7
Q = [date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31), date(2026, 3, 31), date(2026, 6, 30)]


def test_share_series_and_change_hand_calculated():
    revs = {"A": {Q[0]: 100.0, Q[4]: 150.0}, "B": {Q[0]: 300.0, Q[4]: 250.0}, "C": {Q[4]: 100.0}}
    rows = share_series("A", revs, peer_count=4)
    assert rows[0]["share"] == pytest.approx(25.0)  # 100 / 400
    assert rows[1]["share"] == pytest.approx(30.0)  # 150 / 500
    assert rows[1]["reporting"] == 3
    ch, n = share_change_4q("A", revs, Q[4])  # same peers A + B: 150/400 - 100/400
    assert ch == pytest.approx(37.5 - 25.0) and n == 2


def test_share_needs_two_reporters():
    rows = share_series("A", {"A": {Q[0]: 10.0}}, peer_count=3)
    assert rows[0]["share"] is None and "fewer than 2" in rows[0]["reason"]


def test_compute_market_share_records_and_claims():
    revs = {"A": {Q[0]: 100.0, Q[4]: 150.0}, "B": {Q[0]: 300.0, Q[4]: 250.0}}
    claims = [fact("business_profile", "market_share_claim", {"market": "industrial gearboxes", "share_text": "~35%",
                                                              "rank_text": "largest"}, quote="largest maker", page=12)]
    recs, summary = compute_market_share("A", revs, peer_count=2, group=("industry_basic", "Gears"), claims=claims)
    by = {(r.metric, r.period_end): r for r in recs}
    assert by[("market_share_listed_peers", Q[4])].value == pytest.approx(37.5)
    assert by[("market_share_listed_peers", Q[4])].meta["coverage"] == 1.0
    assert by[("market_share_change_4q", Q[4])].value == pytest.approx(12.5)
    assert summary["claims"][0]["share_pct"] == 35.0 and summary["claims"][0]["page"] == 12


def test_peer_group_key():
    assert peer_group_key("Gears", "Industrial Products", 5) == ("industry_basic", "Gears")
    assert peer_group_key("Gears", "Industrial Products", 2) == ("industry", "Industrial Products")


def test_mna_from_announcements_and_facts():
    anns = [{"subject": "Acquisition of 51% stake in Alpha Gears Private Limited for Rs 120 crore",
             "classified_tags": ["acquisition"], "announced_at": datetime(2026, 1, 10, tzinfo=UTC), "exchange_ref": "1"},
            {"subject": "Board approved Scheme of Amalgamation of Beta Drives Limited with the Company",
             "classified_tags": ["merger"], "announced_at": datetime(2024, 1, 5, tzinfo=UTC), "exchange_ref": "2"}]
    facts = [fact("mna", "acquisition", {"counterparty": "Alpha Gears Pvt Ltd", "value_text": "Rs 120 crore",
                                         "stake_text": "51%", "rationale": "adds worm gear range"}, date(2026, 1, 20)),
             fact("reg30", "joint_venture", {"counterparty": "Gamma GmbH"}, date(2025, 5, 1))]
    deals = deals_from_announcements(anns)
    assert deals[0].counterparty == "Alpha Gears Private Limited" and deals[0].stake_pct == 51.0
    recs, summary = compute_mna("INE0BUSN0004", announcements=anns, facts=facts, market_cap=2400 * CR,
                                today=date(2026, 6, 30))
    by = {r.metric: r for r in recs}
    assert by["mna_deal_count_3y"].value == 2.0  # acquisition (merged with the fact) + merger; JV not counted
    assert by["mna_value_to_mcap_3y"].value == pytest.approx(120 / 2400 * 100)
    assert by["mna_value_to_mcap_3y"].meta["deals_without_value"] == 1
    alpha = next(d for d in summary["deals"] if d["type"] == "acquisition")
    assert alpha["rationale"] == "adds worm gear range" and len(alpha["sources"]) == 2


def test_mna_no_deals_is_zero():
    recs, _ = compute_mna("INE0BUSN0004", market_cap=1000 * CR, today=date(2026, 6, 30))
    by = {r.metric: r for r in recs}
    assert by["mna_deal_count_3y"].value == 0.0 and by["mna_value_to_mcap_3y"].value == 0.0


def test_parse_counterparty_and_merge():
    assert parse_counterparty("acquisition of M/s. Delta Pumps Limited") == "Delta Pumps Limited"
    assert parse_counterparty("routine update") is None
    assert len(merge_deals(deals_from_announcements([]))) == 0


def test_segment_mix_merges_case_and_prefers_fy():
    rows = fin({("revenue_from_operations", "FY", date(2026, 3, 31)): 1000 * CR})
    for dim, ptype, end, v in [("Electrical Cables", "FY", date(2026, 3, 31), 700.0),
                               ("Communication cables", "FY", date(2026, 3, 31), 300.0),
                               ("Communication Cables", "FY", date(2026, 3, 31), 300.0),
                               ("Electrical Cables", "Q", date(2026, 6, 30), 200.0),
                               ("Electrical Cables", "FY", date(2025, 3, 31), 560.0),
                               ("Communication cables", "FY", date(2025, 3, 31), 240.0)]:
        rows.append({"period_end": end, "period_type": ptype, "basis": "consolidated", "statement": "segment",
                     "line_item": "segment_revenue", "dimension": dim, "value": v * CR, "unit": "INR"})
    fd = FinData(facts_to_frame(rows))
    end, ptype, dims = segment_mix(fd)
    assert (end, ptype) == (date(2026, 3, 31), "FY") and len(dims) == 2
    recs, summary = compute_business_profile("INE0BUSN0005", fd, [fact("business_profile", "plant",
                                                                       {"location": "Goa", "capacity_text": "1 MTPA"})])
    by = {r.metric: r for r in recs}
    assert by["largest_segment_share"].value == 70.0 and by["largest_segment_share"].meta["segment"] == "Electrical Cables"
    assert by["segment_count"].value == 2.0
    assert summary["segments_xbrl"]["growth_yoy_pct"]["Electrical Cables"] == pytest.approx(25.0)
    assert summary["plants"][0]["location"] == "Goa"
    assert "products" in summary["not_disclosed"]


def test_amfi_monthly_parser():
    recs = amfi_aum.parse_monthly_report((FIXTURES / "amfi_monthly_oct2026.xls").read_bytes())
    by = {r.metric: r for r in recs}
    assert by["mf_aum_total"].period_end == date(2026, 10, 31)
    assert by["mf_aum_total"].value == pytest.approx(8338858.06, abs=0.01)
    assert by["mf_aaum_total"].value == pytest.approx(8517504.70, abs=0.01)
    assert by["mf_aum_equity"].value == pytest.approx(3714550.45, abs=0.01)
    assert by["mf_folios_total"].unit == "count"
    assert all(r.industry_key == "Asset Management Company" for r in recs)
    assert amfi_aum.report_url(2026, 10).endswith("/amoct2026repo.xls")


def test_ppac_parser():
    recs = ppac.parse_consumption((FIXTURES / "ppac_consumption_2025-2026.json").read_text(encoding="utf-8"), "2025-2026")
    tot = {r.period_end: r.value for r in recs if r.metric == "consumption_total"}
    assert len(tot) == 12 and tot[date(2025, 4, 30)] == 20227.0 and tot[date(2026, 3, 31)] == 20604.0
    assert sum(v for d, v in tot.items()) == pytest.approx(241611.0, abs=2)  # the file's TOTAL (rounded per month)
    atf = next(r for r in recs if r.metric == "consumption_atf")
    assert atf.industry_key == "Airline"
    assert "Refineries & Marketing" in industries_with_data()
