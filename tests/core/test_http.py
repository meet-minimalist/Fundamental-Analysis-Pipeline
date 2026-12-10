import httpx
import pytest

from stockintel.core import http as h
from stockintel.core.http import HttpClient, HttpError, RobotsDisallowed


@pytest.fixture(autouse=True)
def _reset_robots():
    h._Robots._cache.clear()
    yield
    h._Robots._cache.clear()


def make_client(handler, **kw):
    events = []
    client = HttpClient(
        "bse",
        transport=httpx.MockTransport(handler),
        min_interval=0,
        max_retries=2,
        health_hook=lambda src, ok, err: events.append((src, ok, err)),
        **kw,
    )
    client._sleep_backoff = lambda attempt, ra: None  # no real waiting in tests
    return client, events


def test_get_json_and_health_ok():
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, json={"ok": True})

    client, events = make_client(handler)
    assert client.get_json("/api/x") == {"ok": True}
    assert events[-1] == ("bse", True, None)


def test_retries_on_503_then_succeeds():
    calls = {"n": 0}

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 2 else httpx.Response(200, text="fine")

    client, _ = make_client(handler)
    assert client.get_text("/page") == "fine"
    assert calls["n"] == 2


def test_404_raises_with_status_and_reports_failure():
    def handler(req):
        return httpx.Response(404)

    client, events = make_client(handler)
    with pytest.raises(HttpError) as exc:
        client.get("/missing")
    assert exc.value.status_code == 404
    assert events[-1][1] is False


def test_robots_disallow_is_obeyed():
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        return httpx.Response(200, text="ok")

    client, _ = make_client(handler)
    assert client.get_text("/public") == "ok"
    with pytest.raises(RobotsDisallowed):
        client.get("/private/data")


def test_cache_returns_stored_response(tmp_path):
    calls = {"n": 0}

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        calls["n"] += 1
        return httpx.Response(200, text=f"v{calls['n']}")

    client, _ = make_client(handler, cache_dir=tmp_path / "cache")
    assert client.get_text("/c", use_cache=True) == "v1"
    assert client.get_text("/c", use_cache=True) == "v1"
    assert client.get_text("/c") == "v2"


def test_download_writes_file_and_hash(tmp_path):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=b"%PDF-1.7 test", headers={"content-type": "application/pdf"})

    client, _ = make_client(handler)
    res = client.download("/doc.pdf", tmp_path, filename="a.pdf")
    assert res.path.read_bytes() == b"%PDF-1.7 test"
    assert len(res.sha256) == 64 and res.size == 13
    assert res.content_type == "application/pdf"
