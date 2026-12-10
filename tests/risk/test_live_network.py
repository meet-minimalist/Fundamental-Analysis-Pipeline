"""Live checks (run on demand: pytest tests/risk -m network). Few requests per source."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from stockintel.core.http import RobotsDisallowed

pytestmark = pytest.mark.network


def test_nse_surveillance_live():
    from stockintel.markets.india.surveillance import NseSurveillance

    nse = NseSurveillance()
    try:
        recs = nse.collect(include_t2t=False)
    finally:
        nse.close()
    assert {"ASM_LT", "GSM", "ESM"} <= {r.measure for r in recs}


def test_crisil_recent_live():
    from stockintel.markets.india.cra import CrisilAdapter

    with CrisilAdapter() as a:
        recs = a.recent_actions(date.today() - timedelta(days=3), page_size=20, max_pages=1)
    assert recs and all(r.agency == "CRISIL" for r in recs)


def test_google_news_is_robots_disallowed():
    from stockintel.markets.india.news import NewsCollector

    c = NewsCollector()
    try:
        with pytest.raises(RobotsDisallowed):
            c.google_news("Gabriel India", 7)
    finally:
        c.close()


def test_ibbi_live():
    from stockintel.markets.india.ibbi import IbbiAnnouncements

    i = IbbiAnnouncements()
    try:
        assert i.recent(date.today() - timedelta(days=30), max_pages=1)
    finally:
        i.close()
