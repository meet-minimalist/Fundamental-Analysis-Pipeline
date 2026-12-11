"""Client for a local SearXNG instance (JSON API), see ``deploy/searxng``.

``SearxngClient().search(query)`` returns a ``SearchResponse``. When SearXNG does not answer
(not installed, Docker not running) the status is ``unavailable`` and the caller degrades
gracefully. The base URL comes from ``config/sources.yaml`` (``searxng.base_url``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from stockintel.core.http import HttpClient, HttpError
from stockintel.core.logging import get_logger

log = get_logger(__name__)

SOURCE = "searxng"
OK, UNAVAILABLE, ERROR = "ok", "unavailable", "error"


@dataclass
class SearchResult:
    title: str
    url: str
    content: str = ""
    engine: str | None = None
    published: date | None = None
    score: float | None = None

    @property
    def domain(self) -> str:
        host = urlsplit(self.url).netloc.lower()
        return host[4:] if host.startswith("www.") else host


@dataclass
class SearchResponse:
    query: str
    status: str  # ok | unavailable | error
    results: list[SearchResult] = field(default_factory=list)
    error: str | None = None
    unresponsive_engines: list[str] = field(default_factory=list)


def _date(v: Any) -> date | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def parse_results(data: dict[str, Any]) -> list[SearchResult]:
    """Parse the SearXNG JSON answer (``format=json``)."""
    out: list[SearchResult] = []
    seen: set[str] = set()
    for r in data.get("results") or []:
        url = (r.get("url") or "").strip()
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        out.append(SearchResult(
            title=" ".join((r.get("title") or "").split()), url=url, content=" ".join((r.get("content") or "").split()),
            engine=r.get("engine") or ((r.get("engines") or [None])[0]), published=_date(r.get("publishedDate")),
            score=r.get("score"),
        ))
    return out


class SearxngClient:
    def __init__(self, http: HttpClient | None = None, *, timeout: float = 15.0):
        self._own = http is None
        self.http = http or HttpClient(SOURCE, max_retries=0, timeout=timeout)

    def close(self) -> None:
        if self._own:
            self.http.close()

    def __enter__(self) -> SearxngClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def search(self, query: str, *, categories: str = "general", language: str = "en", pageno: int = 1
               ) -> SearchResponse:
        params = {"q": query, "format": "json", "categories": categories, "language": language, "pageno": pageno,
                  "safesearch": 0}
        try:
            data = self.http.get_json("/search", params=params)
        except HttpError as exc:
            status = UNAVAILABLE if exc.status_code is None else ERROR
            if exc.status_code == 403:  # JSON format not enabled in settings.yml
                status = ERROR
            log.info("SearXNG %s for %r: %s", status, query, exc)
            return SearchResponse(query, status, error=str(exc)[:300])
        except Exception as exc:  # anything else (bad JSON, disabled source) - treat as unavailable
            return SearchResponse(query, UNAVAILABLE, error=f"{type(exc).__name__}: {exc}"[:300])
        return SearchResponse(query, OK, parse_results(data if isinstance(data, dict) else {}),
                              unresponsive_engines=[str(e[0]) if isinstance(e, list | tuple) else str(e)
                                                    for e in (data.get("unresponsive_engines") or [])]
                              if isinstance(data, dict) else [])

    def ping(self) -> bool:
        return self.search("test").status == OK
