"""API tests that need no database: static site serving, path guard, helpers."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from stockintel.api.app import create_app
from stockintel.api.demo_seed import DEMO_DB, _check_demo, demo_url, next_quarter_end, tiny_pdf
from stockintel.api.files import OutsideReportsError, resolve_report_file
from stockintel.api.queries import parse_range
from stockintel.api.routers.reports import render_markdown
from stockintel.core.storage import Storage


@pytest.fixture
def site(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>APP</body></html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    return TestClient(create_app(static_dir=dist))


def test_spa_serves_index_and_deep_links(site):
    for path in ("/", "/screener", "/company/INE0DEMO0001", "/company/INE0DEMO0001/financials"):
        r = site.get(path)
        assert r.status_code == 200 and "APP" in r.text, path
    assert site.get("/assets/app.js").text == "console.log(1)"
    assert site.get("/favicon.svg").text == "<svg/>"


def test_spa_does_not_hide_api_404_or_leak_files(site):
    r = site.get("/api/not-a-route")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
    r = site.get("/..%2Fsecret.txt")
    assert "secret" not in r.text


def test_app_without_dist_serves_api_only(tmp_path):
    c = TestClient(create_app(static_dir=tmp_path / "missing"))
    assert c.get("/").status_code == 404
    assert c.get("/api/openapi.json").status_code == 200


def test_cors_only_for_vite_dev_server(tmp_path):
    c = TestClient(create_app(static_dir=tmp_path / "missing"))
    ok = c.options(
        "/api/health", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"}
    )
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    bad = c.options(
        "/api/health", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"}
    )
    assert "access-control-allow-origin" not in bad.headers


def test_report_path_guard():
    st = Storage()
    good = st.report_paths("INE0APIT0001", __import__("datetime").date(2026, 1, 1))["md"]
    good.write_text("x", encoding="utf-8")
    assert resolve_report_file(str(good)) == good.resolve()
    assert resolve_report_file("INE0APIT0001/2026-01-01.md") == good.resolve()  # relative to reports/
    assert (
        resolve_report_file("reports/INE0APIT0001/2026-01-01.md") == good.resolve()
    )  # relative to DATA_ROOT
    assert resolve_report_file("INE0APIT0001/missing.md") is None
    assert resolve_report_file(None) is None
    (st.root / "secret.md").write_text("s", encoding="utf-8")
    assert resolve_report_file("reports/../secret.md") is None  # resolves inside reports/, file absent
    for bad in ("../secret.md", "../../secret.md", str(st.root / "secret.md")):
        with pytest.raises(OutsideReportsError):
            resolve_report_file(bad)


def test_render_markdown_escapes_html_and_bad_links():
    html = render_markdown("# T\n\n<b>x</b>\n\n[a](javascript:alert(1))\n\n| a |\n|---|\n| 1 |\n")
    assert "<h1>T</h1>" in html and "<table>" in html
    assert "&lt;b&gt;" in html and "<b>" not in html.replace("<tbody>", "")
    assert 'href="javascript' not in html


def test_parse_range():
    r = parse_range("roe:10:")
    assert (r.name, r.min, r.max) == ("roe", 10.0, None)
    assert parse_range("pe::25").max == 25.0
    with pytest.raises(ValueError):
        parse_range(":1:2")
    with pytest.raises(ValueError):
        parse_range("roe:x:")


def test_demo_seed_refuses_other_databases():
    url = demo_url("postgresql+psycopg://postgres:@127.0.0.1:5432/stockintel")
    assert url.database == DEMO_DB
    with pytest.raises(RuntimeError):
        _check_demo(url.set(database="stockintel"))


def test_demo_helpers():
    from datetime import date

    assert next_quarter_end(date(2026, 9, 30)) == date(2026, 12, 31)
    assert next_quarter_end(date(2026, 12, 31)) == date(2027, 3, 31)
    pdf = tiny_pdf(["Hello (world)"])
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")
