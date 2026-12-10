"""Helpers for exchange-data tests: offline HTTP clients that serve saved samples."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from stockintel.core import http as h
from stockintel.core.http import HttpClient

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "markets_exchange"


def fx(*parts: str) -> Path:
    return FIX.joinpath(*parts)


def load_json(*parts: str):
    return json.loads(fx(*parts).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _reset_robots():
    h._Robots._cache.clear()
    yield
    h._Robots._cache.clear()


def mock_client(source: str, route: Callable[[httpx.Request], httpx.Response | None], calls: list | None = None):
    """HttpClient whose requests go to ``route`` (robots.txt = 404 = allow all)."""

    def handler(req: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(req)
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        resp = route(req)
        return resp if resp is not None else httpx.Response(404)

    client = HttpClient(source, transport=httpx.MockTransport(handler), min_interval=0, max_retries=0)
    client._sleep_backoff = lambda attempt, ra: None
    return client


def json_resp(*parts: str) -> httpx.Response:
    return httpx.Response(200, content=fx(*parts).read_bytes(), headers={"content-type": "application/json"})


def file_resp(*parts: str) -> httpx.Response:
    return httpx.Response(200, content=fx(*parts).read_bytes())


@pytest.fixture
def fxp():
    """``fxp("nse", "file.json")`` -> Path of a saved sample."""
    return fx


@pytest.fixture
def jload():
    return load_json


@pytest.fixture
def make_client():
    return mock_client


@pytest.fixture
def resp():
    class R:
        json = staticmethod(json_resp)
        file = staticmethod(file_resp)

    return R
