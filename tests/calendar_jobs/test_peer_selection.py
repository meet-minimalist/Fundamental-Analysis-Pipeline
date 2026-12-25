import importlib.util
from datetime import date
from pathlib import Path
from types import SimpleNamespace as N

from stockintel.jobs.flows import one_basis_per_period

spec = importlib.util.spec_from_file_location(
    "select_peers", Path(__file__).parents[2] / "scripts" / "select_peers.py")
select_peers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(select_peers)


def test_one_basis_per_period():
    def ref(end, basis):
        return N(period_end=end, period_type="Q", basis=basis)
    a, b = date(2024, 3, 31), date(2024, 6, 30)
    refs = [ref(a, "standalone"), ref(a, "consolidated"), ref(b, "standalone")]
    assert [(r.period_end, r.basis) for r in one_basis_per_period(refs)] == [(a, "consolidated"), (b, "standalone")]


def test_peers_nearest_in_size_then_wider_industry():
    def co(isin, basic, v, pilot=False):
        return N(isin=isin, name=isin, in_pilot=pilot, industry_basic=basic, industry="X", v=v)
    rows = [co("P", "a", 100, True), co("NEAR", "a", 110), co("BIG", "a", 1e6), co("WIDE", "b", 90)]
    assert [r.isin for r in select_peers.select(rows, 1)["a"]] == ["NEAR"]
    assert [r.isin for r in select_peers.select(rows, 3)["a"]] == ["NEAR", "BIG", "WIDE"]
