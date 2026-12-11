"""Helpers shared by the industry adapters."""

from __future__ import annotations

import re

from stockintel.core.http import HealthHook, HttpClient
from stockintel.core.logging import get_logger

log = get_logger(__name__)

# Sources that have no entry in config/sources.yaml yet use the generic "news_rss" settings
# (3 s between requests, robots.txt obeyed). TODO(shared): add "ppac" to config/sources.yaml.
FALLBACK_SOURCE = "news_rss"


def client(source: str, health_hook: HealthHook | None = None) -> HttpClient:
    try:
        return HttpClient(source, health_hook=health_hook)
    except KeyError:
        log.info("Source %s is not in sources.yaml; using %s settings", source, FALLBACK_SOURCE)
        return HttpClient(FALLBACK_SOURCE, health_hook=health_hook)


def slug(text: str, max_len: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return s[:max_len].rstrip("_")
