"""Pillar maths: percentiles, directions, missing components, re-normalisation, total."""

from __future__ import annotations

from datetime import date

import pytest

from stockintel.scoring.pillars import compute_scores, directed, percentiles_with_fallback, weighted

AS_OF = date(2026, 12, 11)
CFG = {
    "min_peers": 3,
    "pillars": {
        "quality": {"weight": 0.6, "components": {
            "roce": {"direction": "higher_better", "weight": 0.5},
            "debt": {"direction": "lower_better", "weight": 0.5}}},
        "value": {"weight": 0.4, "components": {
            "pe": {"direction": "lower_better", "weight": 1.0}}},
    },
}
D = date(2026, 9, 30)


def groups(n: int, basic: str = "B1") -> dict[str, dict[str, str]]:
    return {f"I{i}": {"industry_basic": basic, "industry": "IND", "industry_sector": "SEC"} for i in range(n)}


def by(records, isin, pillar):
    return next(r for r in records if r.isin == isin and r.pillar == pillar)


def test_direction_and_weighted():
    assert directed(80, "higher_better") == 80
    assert directed(80, "lower_better") == 20
    assert weighted([(50, 0.5), (None, 0.5)]) == (50, 0.5)
    assert weighted([(None, 1.0)]) == (None, 0.0)
    v, cov = weighted([(80, 0.25), (40, 0.75)])
    assert v == pytest.approx(50) and cov == 1.0


def test_percentiles_and_directions():
    inputs = {
        "I0": {"roce": (10.0, D), "debt": (2.0, D), "pe": (40.0, D)},
        "I1": {"roce": (20.0, D), "debt": (1.0, D), "pe": (20.0, D)},
        "I2": {"roce": (30.0, D), "debt": (0.0, D), "pe": (10.0, D)},
    }
    recs = compute_scores(inputs, groups(3), AS_OF, CFG)
    best = by(recs, "I2", "quality")
    # roce: highest of 3 -> (2 + 0.5) / 3 = 83.33; debt lowest -> raw 16.67 -> directed 83.33
    comps = best.components["components"]
    assert comps["roce"]["percentile"] == pytest.approx(83.33, abs=0.01)
    assert comps["debt"]["score"] == pytest.approx(83.33, abs=0.01)
    assert comps["roce"]["peer_level"] == "industry_basic" and comps["roce"]["peer_n"] == 3
    assert best.value == pytest.approx(83.33, abs=0.01)
    worst = by(recs, "I0", "total")
    assert worst.value == pytest.approx(16.67, abs=0.01)
    assert by(recs, "I1", "total").value == pytest.approx(50.0)


def test_missing_components_renormalise():
    inputs = {
        "I0": {"roce": (10.0, D), "pe": (40.0, D)},
        "I1": {"roce": (20.0, D), "pe": (20.0, D)},
        "I2": {"roce": (30.0, D)},  # no debt, no pe
    }
    recs = compute_scores(inputs, groups(3), AS_OF, CFG)
    q = by(recs, "I2", "quality")
    assert q.components["coverage"] == 0.5 and q.components["missing"] == ["debt"]
    assert q.value == pytest.approx(83.33, abs=0.01)  # only roce counts
    v = by(recs, "I2", "value")
    assert v.value is None and v.components["coverage"] == 0.0
    t = by(recs, "I2", "total")
    assert t.value == pytest.approx(83.33, abs=0.01)  # value pillar missing: quality only
    assert t.components["coverage"] == pytest.approx(0.6)
    assert t.components["component_coverage"] == pytest.approx(0.3)


def test_peer_fallback_levels():
    g = {"A": {"industry_basic": "X", "industry": "Y", "industry_sector": "Z"},
         "B": {"industry_basic": "X2", "industry": "Y", "industry_sector": "Z"},
         "C": {"industry_basic": "X3", "industry": "Y2", "industry_sector": "Z"},
         "D": {"industry_basic": None, "industry": None, "industry_sector": None}}
    vals = {"A": 1.0, "B": 2.0, "C": 3.0, "D": 4.0}
    res = percentiles_with_fallback(vals, g, min_peers=3)
    assert res["A"].level == "industry_sector" and res["A"].n == 3
    assert res["D"].level == "all" and res["D"].n == 4 and res["D"].percentile == pytest.approx(87.5)


def test_single_company_has_no_percentile():
    recs = compute_scores({"I0": {"roce": (10.0, D)}}, groups(1), AS_OF, CFG)
    assert by(recs, "I0", "total").value is None


def test_real_config_pillars_and_total_present():
    inputs = {f"I{i}": {"roce_3y_avg": (float(i), D), "pe_vs_own_history": (float(10 - i), D)} for i in range(5)}
    recs = compute_scores(inputs, groups(5), AS_OF)
    pillars = {r.pillar for r in recs if r.isin == "I0"}
    assert "total" in pillars and "business_quality" in pillars and len(pillars) == 8
