"""API tests against the throwaway test database (``db_session`` is rolled back after each test)."""

from __future__ import annotations

import pytest

A, B, C = "INE0APIT0001", "INE0APIT0002", "INE0APIT0003"  # same as conftest.py

pytestmark = pytest.mark.db


# --------------------------------------------------------------------------- health, meta, empty data


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["database"] == "ok"


def test_every_list_endpoint_handles_empty_database(client):
    for path in (
        "/api/home",
        "/api/companies",
        "/api/calendar",
        "/api/filings",
        "/api/flags",
        "/api/reports",
        "/api/meta",
    ):
        r = client.get(path)
        assert r.status_code == 200, path
    r = client.get("/api/pipeline")
    assert r.status_code == 200
    body = r.json()
    assert body["queue_table_present"] is False and body["jobs"] == [] and body["llm_backlog"] == 0


def test_meta(client, seed):
    d = client.get("/api/meta").json()
    assert {"level": "industry_basic", "value": "Pharmaceuticals", "count": 1} in d["industries"]
    assert "roe" in d["metrics"] and "growth" in d["pillars"]
    assert d["size_categories"][:2] == ["mid", "small"]


# --------------------------------------------------------------------------- screener


def test_screener_default_sort_and_fields(client, seed):
    d = client.get("/api/companies").json()
    assert d["total"] == 3
    assert [i["isin"] for i in d["items"]] == [C, A, B]  # total score desc
    a = next(i for i in d["items"] if i["isin"] == A)
    assert a["total_score"] == 80.0 and a["scores"] == {"growth": 70.0}
    assert a["price"] == 104.0 and a["market_cap"] == pytest.approx(104.0 * 10_000_000)
    assert a["flags"] == {"exclude": 0, "warning": 1, "info": 0, "total": 1}


def test_screener_filters(client, seed):
    get = lambda **p: [i["isin"] for i in client.get("/api/companies", params=p).json()["items"]]  # noqa: E731
    assert get(q="beta") == [B]
    assert get(q="INE0APIT0003") == [C]
    assert get(industry="Pharmaceuticals") == [C]
    assert sorted(get(industry="Industry X")) == [A, B, C]
    assert get(size="mid") == [B]
    assert get(tier="C") == [A]
    assert sorted(get(pilot="true")) == [A, B]
    assert get(watchlist="true") == [A]
    assert get(score_min=70, score_max=85) == [A]
    assert get(pillar="growth:60:75") == [A]
    assert get(metric="roe:20:25") == [A]  # latest FY 2026 value, not the 2025 one
    assert get(flag="exclude") == [C]
    assert sorted(get(no_flag="exclude")) == [A, B]


def test_screener_sorting_paging_and_columns(client, seed):
    d = client.get("/api/companies", params={"sort": "metric:roe", "order": "asc", "cols": "roe"}).json()
    assert [i["isin"] for i in d["items"]] == [B, A, C]
    assert d["items"][0]["metrics"] == {"roe": 12.0}
    d = client.get(
        "/api/companies", params={"sort": "name", "order": "asc", "page": 2, "page_size": 2}
    ).json()
    assert d["total"] == 3 and [i["isin"] for i in d["items"]] == [C]
    assert client.get("/api/companies", params={"sort": "score:growth"}).json()["items"][0]["isin"] == C
    assert client.get("/api/companies", params={"sort": "market_cap"}).json()["items"][0]["isin"] == B


def test_screener_bad_input(client, seed):
    assert client.get("/api/companies", params={"sort": "nonsense"}).status_code == 422
    assert client.get("/api/companies", params={"metric": "roe:abc:"}).status_code == 422


# --------------------------------------------------------------------------- company detail


def test_company_overview(client, seed):
    d = client.get(f"/api/companies/{A}").json()
    assert d["company"]["isin"] == A and d["company"]["listings"][0]["exchange"] == "NSE"
    assert d["price"]["close"] == 104.0 and d["high_52w"] == 104.0
    assert d["total_score"] == 80.0
    assert [p["pillar"] for p in d["pillars"]] == ["growth"] and d["pillars"][0]["weight"] == 0.2
    assert {m["metric"] for m in d["key_metrics"]} == {"roe", "ebitda_margin"}
    assert d["flags"]["warning"] == 1
    assert d["latest_report"]["has_md"] is True
    assert d["counts"]["documents"] == 1
    assert client.get("/api/companies/INE0APIT9999").status_code == 404


def test_company_prices_financials_metrics(client, seed):
    p = client.get(f"/api/companies/{A}/prices").json()
    assert p["exchange"] == "NSE" and len(p["points"]) == 5
    f = client.get(f"/api/companies/{A}/financials").json()
    assert (f["basis"], f["statement"], f["period_type"]) == ("consolidated", "pl", "Q")
    assert f["periods"] == ["2026-03-31", "2026-06-30"]
    assert f["rows"][0] == {"line_item": "revenue_from_operations", "dimension": "", "values": [1e9, 1e9]}
    assert len(f["available"]) == 2
    bs = client.get(
        f"/api/companies/{A}/financials", params={"basis": "standalone", "statement": "bs"}
    ).json()
    assert bs["period_type"] == "I" and bs["rows"][0]["line_item"] == "total_assets"
    empty = client.get(f"/api/companies/{C}/financials").json()
    assert empty["rows"] == [] and empty["available"] == []
    m = client.get(f"/api/companies/{A}/metrics", params={"names": "roe"}).json()
    assert m["available"] == ["ebitda_margin", "roe"]
    assert [pt["value"] for pt in m["series"][0]["points"]] == [5.0, 22.0]


def test_company_ownership_and_peers(client, seed):
    o = client.get(f"/api/companies/{A}/ownership").json()
    assert o["shareholding"][0]["pct"] == 55.0 and len(o["pledges"]) == 1
    assert len(o["insider_trades"]) == 1 and len(o["deals"]) == 1
    peers = client.get(f"/api/companies/{A}/peers").json()
    assert peers["group_field"] == "industry_basic"
    assert [i["isin"] for i in peers["items"]] == [B, A]  # market cap desc
    assert [i["is_self"] for i in peers["items"]] == [False, True]
    assert peers["metrics"] == ["roe"]
    # alone in its basic industry -> falls back to "industry"
    assert client.get(f"/api/companies/{C}/peers").json()["group_field"] == "industry"


def test_company_management_and_people(client, seed):
    d = client.get(f"/api/companies/{A}/management").json()
    assert d["status_counts"] == {"met": 1, "missed": 1, "pending": 1}
    assert d["hit_rate"] == 0.5
    assert d["guidance"][0]["document"]["source_url"] == "https://example.com/apit.pdf"
    assert [t["module"] for t in d["tone"]] == ["management_tone"]
    people = client.get(f"/api/companies/{A}/people").json()
    assert people[0]["name"] == "Apit Person" and people[0]["current"] is True
    assert people[0]["other_roles"] == [
        {"isin": B, "name": "APIT Beta Ltd", "role": "independent_director", "current": True}
    ]
    assert people[0]["regulatory_actions"][0]["title"] == "APIT order"


def test_company_flags_ratings_regulatory(client, seed):
    flags = client.get(f"/api/companies/{A}/flags").json()
    assert [f["status"] for f in flags] == ["open", "closed"]
    assert len(client.get(f"/api/companies/{A}/flags", params={"status": "open"}).json()) == 1
    assert client.get(f"/api/companies/{A}/ratings").json()[0]["agency"] == "CRISIL"
    reg = client.get(f"/api/companies/{A}/regulatory").json()
    assert len(reg["actions"]) == 1 and reg["surveillance"][0]["measure"] == "ASM_LT"


def test_company_documents_timeline_reports(client, seed):
    docs = client.get(f"/api/companies/{A}/documents").json()
    assert docs["total"] == 1 and docs["doc_types"] == {"transcript": 1}
    assert docs["items"][0]["parse_status"] == "parsed"
    assert (
        client.get(f"/api/companies/{A}/documents", params={"doc_type": "annual_report"}).json()["total"] == 0
    )
    tl = client.get(f"/api/companies/{A}/timeline").json()
    assert {i["kind"] for i in tl} == {"announcement", "expected_event"}
    assert tl == sorted(tl, key=lambda i: i["at"], reverse=True)
    reports = client.get(f"/api/companies/{A}/reports").json()
    assert len(reports) == 2


def test_watchlist_toggle(client, seed):
    r = client.post(f"/api/companies/{B}/watchlist", json={"watchlist": True})
    assert r.status_code == 200 and r.json() == {"isin": B, "is_watchlist": True}
    assert sorted(
        i["isin"] for i in client.get("/api/companies", params={"watchlist": "true"}).json()["items"]
    ) == [A, B]
    r = client.post(f"/api/companies/{B}/watchlist")  # empty body = toggle
    assert r.json()["is_watchlist"] is False
    assert client.post("/api/companies/INE0APIT9999/watchlist", json={"watchlist": True}).status_code == 404


# --------------------------------------------------------------------------- global pages


def test_home(client, seed):
    d = client.get("/api/home").json()
    assert d["alerts"][0]["company"]["isin"] == C  # newest open flag first
    assert [i["isin"] for i in d["top_ideas"]] == [A, B]  # C has an exclusion flag
    assert [e["company"]["isin"] for e in d["due_this_week"]] == [A]
    assert [e["company"]["isin"] for e in d["overdue"]] == [B]
    assert d["stats"]["companies"] == 3 and d["stats"]["open_flags"]["exclude"] == 1


def test_calendar(client, seed):
    assert [i["company"]["isin"] for i in client.get("/api/calendar").json()] == [
        A
    ]  # default: -7 .. +30 days
    start = (seed.today - __import__("datetime").timedelta(days=30)).isoformat()
    items = client.get("/api/calendar", params={"from": start}).json()
    assert [(i["company"]["isin"], i["status"]) for i in items] == [(B, "overdue"), (A, "expected")]
    assert [
        i["company"]["isin"] for i in client.get("/api/calendar", params={"status": "expected"}).json()
    ] == [A]
    assert client.get("/api/calendar", params={"isin": B, "event_type": "transcript", "from": start}).json()[
        0
    ]["effective_date"]
    assert client.get("/api/calendar", params={"from": "2030-01-02", "to": "2030-01-01"}).status_code == 422


def test_filings(client, seed):
    d = client.get("/api/filings").json()
    assert d["total"] == 2 and d["items"][0]["parse_status"] == "parsed"
    assert d["types"] == {"results": 1, "unclassified": 1}
    assert (
        client.get("/api/filings", params={"type": "unclassified"}).json()["items"][0]["subject"]
        == "APIT other"
    )
    assert client.get("/api/filings", params={"q": "Beta"}).json()["total"] == 1


def test_flags(client, seed):
    d = client.get("/api/flags").json()
    assert d["total"] == 2 and d["by_severity"] == {"exclude": 1, "warning": 1}
    assert client.get("/api/flags", params={"severity": "exclude"}).json()["items"][0]["company"]["isin"] == C
    assert client.get("/api/flags", params={"status": "all"}).json()["total"] == 3
    assert client.get("/api/flags", params={"q": "pledge"}).json()["total"] == 1


def test_reports_library_and_downloads(client, seed):
    good, outside, missing = (seed.reports[k].id for k in ("good", "outside", "missing"))
    d = client.get("/api/reports").json()
    assert d["total"] == 3
    by_id = {i["id"]: i for i in d["items"]}
    assert by_id[good]["has_md"] and by_id[good]["has_pdf"]
    assert not by_id[outside]["has_md"] and not by_id[missing]["has_md"]

    detail = client.get(f"/api/reports/{good}").json()
    assert "<h1>APIT report</h1>" in detail["html"] and "<table>" in detail["html"]
    assert "<script>" not in detail["html"]  # raw HTML is escaped

    md = client.get(f"/api/reports/{good}/file/md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    pdf = client.get(f"/api/reports/{good}/file/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    assert client.get(f"/api/reports/{outside}/file/md").status_code == 403
    assert client.get(f"/api/reports/{outside}/file/pdf").status_code == 403
    assert client.get(f"/api/reports/{outside}").json()["markdown"] is None
    assert client.get(f"/api/reports/{missing}/file/md").status_code == 404
    assert client.get(f"/api/reports/{good}/file/exe").status_code == 404
    assert client.get("/api/reports/999999").status_code == 404


def test_pipeline(client, seed, queue_table):
    d = client.get("/api/pipeline").json()
    assert d["queue_table_present"] is True
    assert {"queue": "llm", "status": "todo", "count": 3} in d["jobs"]
    assert d["llm_backlog"] == 3
    assert len(d["recent_failed"]) == 2 and d["recent_failed"][0]["queue"] == "io"
    assert d["sources"][0] == {**d["sources"][0], "source": "apit_source", "status": "down"}
    assert d["documents_by_status"] == {"parsed": 1}
    assert d["disk"]["free_gb"] > 0
    assert d["table_counts"]["company"] == 3


def test_settings(client, seed):
    d = client.get("/api/settings").json()
    names = [p["name"] for p in d["pillars"]]
    assert "growth" in names
    assert abs(sum(p["weight"] for p in d["pillars"]) - 1.0) < 1e-9
    assert any(r["id"] == "going_concern_doubt" and r["severity"] == "exclude" for r in d["redflag_rules"])
    assert [c["isin"] for c in d["watchlist"]] == [A]
    assert "deep_tier_size" in d["universe"]
