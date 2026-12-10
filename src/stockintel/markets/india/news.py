"""Company news from RSS -> ``NewsRecord`` (deduplicated, tracking parameters removed).

Sources:
* Google News RSS search (``news.google.com/rss/search``): **robots.txt disallows /rss** for all user
  agents (checked 2026-12-10), so ``HttpClient`` refuses it (RobotsDisallowed). The code is kept so it
  works if the rule changes; the service records the refusal.
* Bing News RSS search (``www.bing.com/news/search?format=rss``) per company: allowed by robots.txt.
* Business-news RSS feeds (``BUSINESS_FEEDS``): matched to companies by name in the title/summary.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit, urlunsplit

import feedparser

from stockintel.core.contracts import NewsRecord
from stockintel.core.http import HealthHook, HttpClient
from stockintel.core.logging import get_logger

log = get_logger(__name__)

BUSINESS_FEEDS = {
    "Economic Times - Markets": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "Economic Times - Companies": "https://economictimes.indiatimes.com/news/company/rssfeeds/2143429.cms",
    "Mint - Companies": "https://www.livemint.com/rss/companies",
    "Business Standard - Companies": "https://www.business-standard.com/rss/companies-101.rss",
    "BusinessLine - Companies": "https://www.thehindubusinessline.com/companies/feeder/default.rss",
    "Financial Express - Business": "https://www.financialexpress.com/business/feed/",
    "Moneycontrol - Business": "https://www.moneycontrol.com/rss/business.xml",
}

_TRACKING = re.compile(r"^(utm_[a-z]+|fbclid|gclid|dclid|mc_[a-z]+|ref|ref_src|refsrc|cmpid|ocid|from|"
                       r"source|campaign|_ga|yclid|igshid|spm|ito|tok)$", re.I)


def clean_url(url: str) -> str:
    """Unwrap redirect links (Bing ``apiclick``) and drop tracking parameters and fragments."""
    url = html.unescape((url or "").strip())
    parts = urlsplit(url)
    if "bing.com" in parts.netloc and "apiclick" in parts.path:
        inner = parse_qs(parts.query).get("url")
        if inner:
            return clean_url(inner[0])
    q = [(k, v) for k, vs in parse_qs(parts.query, keep_blank_values=True).items() for v in vs
         if not _TRACKING.match(k)]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, urlencode(q), ""))


def _strip_html(text: str | None) -> str | None:
    if not text:
        return None
    t = re.sub(r"<[^>]+>", " ", html.unescape(text))
    t = " ".join(t.split())
    return t or None


def _published(entry) -> datetime | None:
    st = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime(*st[:6], tzinfo=UTC) if st else None


def parse_feed(content: bytes | str, source: str | None = None) -> list[NewsRecord]:
    feed = feedparser.parse(content)
    out = []
    for e in feed.entries:
        link, title = e.get("link"), _strip_html(e.get("title"))
        if not link or not title:
            continue
        src = source
        if isinstance(e.get("source"), dict):
            src = e["source"].get("title") or src
        src = src or e.get("news_source") or (feed.feed.get("title") if feed.get("feed") else None)
        out.append(NewsRecord(title=title, url=clean_url(link), source=(src or None) and str(src)[:128],
                              published_at=_published(e), summary=_strip_html(e.get("summary"))))
    return out


def _title_key(title: str) -> str:
    t = re.sub(r"\s+[-|–]\s+[^-|–]{2,40}$", "", title.lower())  # " - Economic Times"
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def dedupe(records: list[NewsRecord]) -> list[NewsRecord]:
    seen_url, seen_title, out = set(), set(), []
    for r in records:
        tk = (r.isin, _title_key(r.title))
        if r.url in seen_url or tk in seen_title:
            continue
        seen_url.add(r.url)
        seen_title.add(tk)
        out.append(r)
    return out


def recent(records: list[NewsRecord], days: int, now: datetime | None = None) -> list[NewsRecord]:
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    return [r for r in records if r.published_at is None or r.published_at >= cutoff]


def google_news_url(query: str, days: int) -> str:
    q = f'"{query}" when:{days}d'
    return f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-IN&gl=IN&ceid=IN:en"


def bing_news_url(query: str) -> str:
    return f"https://www.bing.com/news/search?q={quote_plus(chr(34) + query + chr(34))}&format=rss&cc=IN&setlang=en-IN"


def _client(source: str, health_hook: HealthHook | None) -> HttpClient:
    """HttpClient for a source that may not be in sources.yaml yet.

    TODO(shared): add ``bing_news`` and ``news_rss`` entries to config/sources.yaml; until then the
    google_news settings (5 s gap, robots on) are used under the new source name.
    """
    try:
        return HttpClient(source, health_hook=health_hook)
    except KeyError:
        client = HttpClient("google_news", health_hook=health_hook)
        client.source, client.base_url = source, None
        return client


class NewsCollector:
    def __init__(self, *, health_hook: HealthHook | None = None):
        self.health_hook = health_hook
        self._clients: dict[str, HttpClient] = {}

    def _http(self, source: str) -> HttpClient:
        if source not in self._clients:
            self._clients[source] = _client(source, self.health_hook)
        return self._clients[source]

    def close(self) -> None:
        for c in self._clients.values():
            c.close()

    def google_news(self, query: str, days: int = 7) -> list[NewsRecord]:
        """Raises ``RobotsDisallowed`` while news.google.com disallows /rss."""
        return recent(parse_feed(self._http("google_news").get_bytes(google_news_url(query, days))), days)

    def bing_news(self, query: str, days: int = 7) -> list[NewsRecord]:
        return recent(parse_feed(self._http("bing_news").get_bytes(bing_news_url(query)), "Bing News"), days)

    def business_feeds(self, days: int = 7, feeds: dict[str, str] | None = None) -> tuple[list[NewsRecord], dict]:
        """All items of the business feeds; returns (records, {feed name: "ok" | error})."""
        out, status = [], {}
        for name, url in (feeds or BUSINESS_FEEDS).items():
            try:
                out.extend(parse_feed(self._http("news_rss").get_bytes(url), name))
                status[name] = "ok"
            except Exception as exc:  # one broken feed must not stop the others
                status[name] = f"{type(exc).__name__}: {exc}"[:200]
                log.warning("news feed %s failed: %s", name, exc)
        return recent(out, days), status
