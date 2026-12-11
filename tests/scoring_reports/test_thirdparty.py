"""SearXNG client (unavailable path, parsing a saved sample), discovery filters, extractor helpers."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from stockintel.core import http as h
from stockintel.core.http import HttpClient
from stockintel.thirdparty import discovery as disc
from stockintel.thirdparty.extractor import parse_price, summarize_facts
from stockintel.thirdparty.searxng import SearchResponse, SearxngClient, parse_results

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "scoring_reports"


def sample() -> dict:
    return json.loads((FIX / "searxng_sample.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _reset_robots():
    h._Robots._cache.clear()
    yield
    h._Robots._cache.clear()


def client_with(handler) -> SearxngClient:
    return SearxngClient(HttpClient("searxng", transport=httpx.MockTransport(handler), max_retries=0,
                                    min_interval=0, cache_dir=None))


def test_unavailable_when_connection_refused():
    def handler(req):
        raise httpx.ConnectError("connection refused", request=req)

    res = client_with(handler).search("anything")
    assert res.status == "unavailable" and res.results == [] and "refused" in (res.error or "")


def test_error_when_json_format_disabled():
    res = client_with(lambda req: httpx.Response(403, text="Forbidden")).search("x")
    assert res.status == "error"


def test_search_parses_sample_and_sends_json_format():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json=sample())

    res = client_with(handler).search('"Sample Gears" initiating coverage pdf')
    assert res.status == "ok"
    assert seen[0].url.params["format"] == "json" and seen[0].url.path == "/search"
    assert len(res.results) == 7  # duplicate URL removed
    first = res.results[0]
    assert first.domain == "icicidirect.com" and first.published.isoformat() == "2026-10-02"
    assert res.unresponsive_engines == ["qwant"]


def test_parse_results_skips_bad_urls():
    assert parse_results({"results": [{"url": "javascript:x", "title": "t"}, {"title": "no url"}]}) == []


def test_classify_url_allow_list():
    assert disc.classify_url("https://www.icicidirect.com/research/a.pdf") == ("ICICI Securities", "broker")
    assert disc.classify_url("https://research.motilaloswal.com/x/report.pdf") == ("Motilal Oswal", "broker")
    assert disc.classify_url("https://www.ibef.org/download/x.pdf") == ("IBEF", "industry")
    assert disc.classify_url("https://www.icicidirect.com/login?next=/a.pdf") is None  # login page
    assert disc.classify_url("https://www.sharekhan.com/research/page") is None  # not a PDF
    assert disc.classify_url("https://evil-icicidirect.com/a.pdf") is None  # not a subdomain
    assert disc.classify_url("https://www.randomblog.example/a.pdf") is None


def test_candidates_from_sample():
    resp = SearchResponse("q", "ok", parse_results(sample()))
    cands = disc.candidates_from(resp)
    urls = [c.url for c in cands]
    assert len(cands) == 4
    assert all("login" not in u and "randomblog" not in u for u in urls)
    relevant = [c for c in cands if c.report_type == "broker" and disc.relevant(c, "Sample Gears Ltd", "SAMPLEG")]
    assert {c.publisher for c in relevant} == {"ICICI Securities", "Motilal Oswal"}


def test_discover_candidates_stops_when_unavailable():
    class Down:
        def search(self, q):
            return SearchResponse(q, "unavailable", error="refused")

    status, cands, runs = disc.discover_candidates(Down(), "Sample Gears Ltd", "SAMPLE", "Heavy Electrical Equipment")
    assert status == "unavailable" and cands == [] and runs == 1


def test_discover_candidates_with_sample():
    class Up:
        def search(self, q):
            return SearchResponse(q, "ok", parse_results(sample()))

    status, cands, runs = disc.discover_candidates(Up(), "Sample Gears Ltd", "SAMPLE", "Heavy Electrical Equipment")
    assert status == "ok" and runs == len(disc.company_queries("Sample Gears Ltd", "SAMPLE")) + 1
    assert {c.report_type for c in cands} == {"broker", "industry"}
    assert len({c.url for c in cands}) == len(cands) == 3


def test_company_queries():
    q = disc.company_queries("Elecon Engineering Co. Ltd.", "ELECON")
    assert q[0] == '"Elecon Engineering" initiating coverage pdf' and any("ELECON" in x for x in q)


def test_parse_price_and_summary():
    assert parse_price("Rs 1,250") == Decimal("1250")
    assert parse_price("TP: INR 845.5") == Decimal("845.5")
    assert parse_price("not given") is None
    facts = [SimpleNamespace(validated=True, key="rating", value={"rating": "buy", "target_price_text": "Rs 620"}),
             SimpleNamespace(validated=True, key="thesis", value={"point": "Order book is strong", "stance": "positive"}),
             SimpleNamespace(validated=False, key="thesis", value={"point": "invented", "stance": "negative"})]
    info = summarize_facts(facts)
    assert info == {"rating": "buy", "target_price": Decimal("620"), "summary": "positive: Order book is strong"}
