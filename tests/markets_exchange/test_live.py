"""Live checks against NSE / BSE (run on demand: -m network). Few calls only."""

from datetime import date, timedelta

import pytest

from stockintel.markets.india.bse import BseAdapter
from stockintel.markets.india.nse import NseAdapter


@pytest.mark.network
def test_live_nse_calendar_and_annual_reports():
    with NseAdapter() as nse:
        ev = nse.event_calendar(date.today(), date.today() + timedelta(days=10))
        ar = nse.annual_reports("CRAFTSMAN")
    assert isinstance(ev, list)
    assert ar and ar[0].url.startswith("https://")


@pytest.mark.network
def test_live_bse_industry():
    with BseAdapter() as bse:
        info = bse.industry_classification(["543276"], use_cache=False)
    assert info["543276"].basic_industry
