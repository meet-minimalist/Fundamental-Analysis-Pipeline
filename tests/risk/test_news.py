from __future__ import annotations

from datetime import UTC, datetime

from stockintel.core.contracts import NewsRecord
from stockintel.markets.india import news
from stockintel.markets.india.entity_match import CompanyRef, EntityMatcher
from tests.conftest import fixture_path


def test_clean_url():
    assert news.clean_url("https://x.com/a/b.html?utm_source=rss&utm_medium=feed&id=5#top") == "https://x.com/a/b.html?id=5"
    bing = ("http://www.bing.com/news/apiclick.aspx?ref=FexRss&aid=&tid=1&url=https%3a%2f%2fwww.business-standard.com"
            "%2fmarkets%2fnews%2fa.html%3futm_source%3drss&c=1&mkt=en-in")
    assert news.clean_url(bing) == "https://www.business-standard.com/markets/news/a.html"


def test_parse_bing_feed():
    recs = news.parse_feed(fixture_path("risk", "rss_bing_gabriel.xml").read_bytes(), "Bing News")
    assert len(recs) == 6
    assert all("bing.com" not in r.url and "utm_" not in r.url for r in recs)
    assert all(r.published_at is not None for r in recs)
    m = EntityMatcher([CompanyRef(1, "INE524A01029", "Gabriel India Ltd.", {"GABRIEL"})])
    assert any(m.find_in_text(r.title) for r in recs)


def test_parse_business_feed():
    recs = news.parse_feed(fixture_path("risk", "rss_et_companies.xml").read_bytes(), "ET")
    assert len(recs) == 6 and all(r.title and r.url.startswith("http") for r in recs)


def test_dedupe_and_recent():
    t = datetime(2026, 12, 10, tzinfo=UTC)
    a = NewsRecord(title="Gabriel India Q2 profit rises - Economic Times", url="https://a/1", published_at=t)
    b = NewsRecord(title="Gabriel India Q2 profit rises - Mint", url="https://b/2", published_at=t)
    c = NewsRecord(title="Other", url="https://a/1", published_at=t)
    assert news.dedupe([a, b, c]) == [a]
    old = NewsRecord(title="old", url="https://c", published_at=datetime(2026, 1, 1, tzinfo=UTC))
    assert news.recent([a, old], 7, now=t) == [a]


def test_query_urls():
    assert "news.google.com/rss/search" in news.google_news_url("Gabriel India", 7)
    assert "format=rss" in news.bing_news_url("Gabriel India")
