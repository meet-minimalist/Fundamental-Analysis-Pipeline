"""Polite HTTP client for all collectors.

* One minimum gap between requests to the same host (process-wide), from ``sources.yaml``.
* Retries with exponential back-off on network errors, HTTP 429 and 5xx (obeys Retry-After).
* robots.txt is obeyed (RFC 9309: 4xx = no rules, 5xx/unreachable = disallow all).
* Optional on-disk cache for GET responses.
* A health hook reports success/failure per source (the job layer writes ``source_health``).

Rules: no captcha solving, no proxy rotation, no fingerprint spoofing, no login-protected pages.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import random
import threading
import time
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from stockintel.core.config import get_settings, source_config
from stockintel.core.logging import get_logger

log = get_logger(__name__)

HealthHook = Callable[[str, bool, str | None], None]


class HttpError(Exception):
    def __init__(self, message: str, status_code: int | None = None, url: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.url = url


class RobotsDisallowed(HttpError):
    pass


class SourceDisabled(HttpError):
    pass


@dataclass(frozen=True)
class DownloadResult:
    url: str
    path: Path
    sha256: str
    size: int
    content_type: str | None


class _Throttle:
    """Process-wide minimum interval per host."""

    _locks: dict[str, threading.Lock] = {}
    _last: dict[str, float] = {}
    _guard = threading.Lock()

    @classmethod
    def wait(cls, host: str, min_interval: float) -> None:
        with cls._guard:
            lock = cls._locks.setdefault(host, threading.Lock())
        with lock:
            gap = time.monotonic() - cls._last.get(host, 0.0)
            delay = min_interval - gap
            if delay > 0:
                time.sleep(delay + random.uniform(0, min_interval * 0.25))
            cls._last[host] = time.monotonic()


class _Robots:
    _cache: dict[str, tuple[float, urllib.robotparser.RobotFileParser]] = {}
    _guard = threading.Lock()
    TTL = 24 * 3600

    @classmethod
    def allowed(cls, client: httpx.Client, url: str, user_agent: str, min_interval: float) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        with cls._guard:
            cached = cls._cache.get(origin)
        if cached is None or time.time() - cached[0] > cls.TTL:
            parser = urllib.robotparser.RobotFileParser()
            try:
                _Throttle.wait(parts.netloc, min_interval)
                resp = client.get(origin + "/robots.txt", timeout=15)
                if resp.status_code >= 500:
                    parser.disallow_all = True
                elif resp.status_code >= 400:
                    parser.allow_all = True
                else:
                    parser.parse(resp.text.splitlines())
            except httpx.HTTPError:
                parser.disallow_all = True  # unreachable: be conservative, retry after TTL
            cached = (time.time(), parser)
            with cls._guard:
                cls._cache[origin] = cached
        return cached[1].can_fetch(user_agent, url)


class HttpClient:
    """HTTP client bound to one source of ``config/sources.yaml``.

    Example::

        with HttpClient("bse") as http:
            data = http.get_json(http.cfg["api_url"] + "/BseIndiaAPI/api/...", params={...})
    """

    RETRY_STATUS = {429, 500, 502, 503, 504}

    def __init__(
        self,
        source: str,
        *,
        headers: dict[str, str] | None = None,
        min_interval: float | None = None,
        respect_robots: bool | None = None,
        cache_ttl_hours: float | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        transport: httpx.BaseTransport | None = None,
        health_hook: HealthHook | None = None,
        cache_dir: Path | None = None,
    ):
        settings = get_settings()
        self.source = source
        self.cfg: dict[str, Any] = source_config(source)
        self.base_url: str | None = self.cfg.get("base_url")
        self.min_interval = float(min_interval if min_interval is not None else self.cfg["min_interval_seconds"])
        self.respect_robots = bool(respect_robots if respect_robots is not None else self.cfg["respect_robots"])
        self.cache_ttl_hours = cache_ttl_hours if cache_ttl_hours is not None else settings.http.cache_ttl_hours
        self.max_retries = max_retries if max_retries is not None else settings.http.max_retries
        self.user_agent = self.cfg.get("user_agent") or settings.http.user_agent
        self.health_hook = health_hook
        self.cache_dir = cache_dir or (settings.data_root / "cache" / "http" / source)
        base_headers = {
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
        }
        base_headers.update(self.cfg.get("headers") or {})
        base_headers.update(headers or {})
        self._client = httpx.Client(
            headers=base_headers,
            timeout=timeout or settings.http.timeout_seconds,
            follow_redirects=True,
            transport=transport,
        )

    # ------------------------------------------------------------------ public API

    def url(self, path_or_url: str) -> str:
        if path_or_url.startswith(("http://", "https://")):
            return path_or_url
        if not self.base_url:
            raise ValueError(f"Source {self.source} has no base_url")
        return urljoin(self.base_url.rstrip("/") + "/", path_or_url.lstrip("/"))

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        data: Any = None,
        json_body: Any = None,
        use_cache: bool = False,
    ) -> httpx.Response:
        if not self.cfg.get("enabled", True):
            raise SourceDisabled(f"Source {self.source} is disabled in config/sources.yaml")
        full = self.url(url)
        if use_cache and method == "GET":
            cached = self._cache_get(full, params)
            if cached is not None:
                return cached
        if self.respect_robots and not _Robots.allowed(self._client, full, self.user_agent, self.min_interval):
            raise RobotsDisallowed(f"robots.txt disallows {full}", url=full)

        host = urlsplit(full).netloc
        attempt = 0
        while True:
            attempt += 1
            _Throttle.wait(host, self.min_interval)
            try:
                resp = self._client.request(method, full, params=params, headers=headers, data=data, json=json_body)
            except httpx.TransportError as exc:
                if attempt > self.max_retries:
                    self._health(False, f"{type(exc).__name__}: {exc}")
                    raise HttpError(f"{type(exc).__name__} for {full}: {exc}", url=full) from exc
                self._sleep_backoff(attempt, None)
                continue
            if resp.status_code in self.RETRY_STATUS and attempt <= self.max_retries:
                self._sleep_backoff(attempt, resp.headers.get("Retry-After"))
                continue
            if resp.status_code >= 400:
                self._health(False, f"HTTP {resp.status_code}")
                raise HttpError(f"HTTP {resp.status_code} for {full}", status_code=resp.status_code, url=full)
            self._health(True, None)
            if use_cache and method == "GET":
                self._cache_put(full, params, resp)
            return resp

    def get(self, url: str, **kw: Any) -> httpx.Response:
        return self.request("GET", url, **kw)

    def get_json(self, url: str, **kw: Any) -> Any:
        resp = self.get(url, **kw)
        try:
            return resp.json()
        except ValueError as exc:
            raise HttpError(f"Response is not JSON: {self.url(url)}", resp.status_code, self.url(url)) from exc

    def get_text(self, url: str, **kw: Any) -> str:
        return self.get(url, **kw).text

    def get_bytes(self, url: str, **kw: Any) -> bytes:
        return self.get(url, **kw).content

    def download(
        self, url: str, dest_dir: Path, *, filename: str | None = None, params: dict[str, Any] | None = None
    ) -> DownloadResult:
        """Download to ``dest_dir`` and return path, SHA-256 and size."""
        resp = self.get(url, params=params)
        dest_dir.mkdir(parents=True, exist_ok=True)
        content = resp.content
        digest = hashlib.sha256(content).hexdigest()
        name = filename or digest
        path = dest_dir / name
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(content)
        tmp.replace(path)
        return DownloadResult(
            url=self.url(url), path=path, sha256=digest, size=len(content),
            content_type=resp.headers.get("content-type"),
        )

    def warmup(self, path: str = "/") -> None:
        """Visit a public page first (some sites set session cookies there)."""
        self.get(path)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ internals

    def _health(self, ok: bool, error: str | None) -> None:
        if self.health_hook:
            try:
                self.health_hook(self.source, ok, error)
            except Exception:  # never let health reporting break a collector
                log.exception("health hook failed")

    def _sleep_backoff(self, attempt: int, retry_after: str | None) -> None:
        delay = min(60.0, 2.0 ** attempt) + random.uniform(0, 1)
        if retry_after:
            with contextlib.suppress(ValueError):
                delay = max(delay, float(retry_after))
        log.debug("%s: retry %d in %.1fs", self.source, attempt, delay)
        time.sleep(delay)

    def _cache_key(self, url: str, params: dict[str, Any] | None) -> Path:
        raw = url + "?" + json.dumps(params or {}, sort_keys=True, default=str)
        return self.cache_dir / hashlib.sha1(raw.encode()).hexdigest()

    def _cache_get(self, url: str, params: dict[str, Any] | None) -> httpx.Response | None:
        key = self._cache_key(url, params)
        meta_path, body_path = key.with_suffix(".json"), key.with_suffix(".bin")
        if not (meta_path.exists() and body_path.exists()):
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if time.time() - meta["fetched_at"] > self.cache_ttl_hours * 3600:
            return None
        return httpx.Response(
            meta["status_code"],
            headers=meta["headers"],
            content=body_path.read_bytes(),
            request=httpx.Request("GET", url),
        )

    def _cache_put(self, url: str, params: dict[str, Any] | None, resp: httpx.Response) -> None:
        key = self._cache_key(url, params)
        key.parent.mkdir(parents=True, exist_ok=True)
        keep = {k: v for k, v in resp.headers.items() if k.lower() in ("content-type", "last-modified", "etag")}
        key.with_suffix(".bin").write_bytes(resp.content)
        key.with_suffix(".json").write_text(
            json.dumps({"url": url, "status_code": resp.status_code, "headers": keep, "fetched_at": time.time()}),
            encoding="utf-8",
        )
