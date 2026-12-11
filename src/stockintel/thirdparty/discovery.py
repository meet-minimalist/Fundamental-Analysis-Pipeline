"""Discovery of public broker and industry research reports through SearXNG.

Only PDF links on the allow-listed domains below are kept. Login, sign-up, subscription and
account pages are never fetched (``BLOCKED_PATH``). The reports are stored privately in the
document store; reports show only short summaries.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from stockintel.thirdparty.searxng import SearchResponse, SearchResult, SearxngClient

# Allowed domains -> (publisher, report type). Subdomains are allowed too (research.x.com).
# Brokers publish free research PDFs on these sites; industry sources publish sector reports.
# Edit this list to add a publisher. Do not add sites that need a login for their PDFs.
BROKER_DOMAINS: dict[str, str] = {
    "icicidirect.com": "ICICI Securities",
    "icicisecurities.com": "ICICI Securities",
    "motilaloswal.com": "Motilal Oswal",
    "kotaksecurities.com": "Kotak Securities",
    "hdfcsec.com": "HDFC Securities",
    "sharekhan.com": "Sharekhan",
    "axisdirect.in": "Axis Securities",
    "axissecurities.in": "Axis Securities",
    "angelone.in": "Angel One",
    "religareonline.com": "Religare Broking",
    "geojit.com": "Geojit",
    "prabhudaslilladher.com": "Prabhudas Lilladher",
    "plindia.com": "Prabhudas Lilladher",
    "nirmalbang.com": "Nirmal Bang",
    "emkayglobal.com": "Emkay Global",
    "ventura1.com": "Ventura Securities",
    "choiceindia.com": "Choice Broking",
    "bpwealth.com": "BP Wealth",
    "arihantcapital.com": "Arihant Capital",
    "jmfl.com": "JM Financial",
    "anandrathi.com": "Anand Rathi",
    "smcindiaonline.com": "SMC Global",
    "khambattasecurities.com": "Khambatta Securities",
    "ashikagroup.com": "Ashika Group",
    "stoxkart.com": "Stoxkart",
}
INDUSTRY_DOMAINS: dict[str, str] = {
    "ibef.org": "IBEF",
    "careedge.in": "CareEdge Research",
    "careratings.com": "CareEdge Research",
    "icra.in": "ICRA Research",
    "crisil.com": "CRISIL Research",
    "indiaratings.co.in": "India Ratings",
    "investindia.gov.in": "Invest India",
    "niti.gov.in": "NITI Aayog",
    "commerce.gov.in": "Ministry of Commerce",
    "dpiit.gov.in": "DPIIT",
    "rbi.org.in": "RBI",
}
BLOCKED_PATH = re.compile(r"login|log-in|signin|sign-in|signup|sign-up|register|subscribe|subscription|account|"
                          r"/auth|checkout|payment|cart|password", re.I)
PDF_PATH = re.compile(r"\.pdf($|[?#])|/pdf/|[?&](?:file|doc)=[^&]*\.pdf", re.I)


@dataclass
class Candidate:
    url: str
    title: str
    snippet: str
    domain: str
    publisher: str
    report_type: str  # broker | industry
    query: str


def _match_domain(domain: str, table: dict[str, str]) -> str | None:
    for d, name in table.items():
        if domain == d or domain.endswith("." + d):
            return name
    return None


def classify_url(url: str) -> tuple[str, str] | None:
    """(publisher, report_type) for an allowed PDF URL, else None."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return None
    if BLOCKED_PATH.search(parts.path + "?" + parts.query):
        return None
    if not PDF_PATH.search(parts.path + ("?" + parts.query if parts.query else "")):
        return None
    host = parts.netloc.lower().split(":")[0]
    host = host[4:] if host.startswith("www.") else host
    if (name := _match_domain(host, BROKER_DOMAINS)) is not None:
        return name, "broker"
    if (name := _match_domain(host, INDUSTRY_DOMAINS)) is not None:
        return name, "industry"
    return None


def _short_name(name: str) -> str:
    """'Elecon Engineering Co. Ltd.' -> 'Elecon Engineering'."""
    s = re.sub(r"\b(limited|ltd\.?|co\.?|company|india|the|\(india\))\b", " ", name, flags=re.I)
    s = " ".join(s.replace(".", " ").split())
    return s or name


def company_queries(name: str, symbol: str | None = None) -> list[str]:
    short = _short_name(name)
    q = [f'"{short}" initiating coverage pdf', f'"{short}" research report target price', f'"{short}" result update pdf']
    if symbol:
        q.append(f'"{symbol}" share target price research report pdf')
    return q


def industry_queries(industry: str) -> list[str]:
    return [f'"{industry}" industry report India pdf']


def candidates_from(resp: SearchResponse, *, want: str | None = None) -> list[Candidate]:
    out = []
    for r in resp.results:
        cls = classify_url(r.url)
        if cls is None or (want and cls[1] != want):
            continue
        out.append(Candidate(r.url, r.title, r.content, r.domain, cls[0], cls[1], resp.query))
    return out


def relevant(c: Candidate | SearchResult, name: str, symbol: str | None = None) -> bool:
    """The title or snippet names the company (short name words or symbol)."""
    text = f"{c.title} {getattr(c, 'snippet', '') or getattr(c, 'content', '')} {c.url}".lower()
    words = [w.lower() for w in _short_name(name).split() if len(w) > 2][:2]
    if symbol and symbol.lower() in text:
        return True
    return bool(words) and all(w in text for w in words)


def discover_candidates(client: SearxngClient, name: str, symbol: str | None = None, industry: str | None = None
                        ) -> tuple[str, list[Candidate], int]:
    """Run the queries. Returns (status, candidates, queries run). Stops when SearXNG is unavailable."""
    found: dict[str, Candidate] = {}
    runs = 0
    for q in company_queries(name, symbol):
        resp = client.search(q)
        runs += 1
        if resp.status != "ok":
            return resp.status, list(found.values()), runs
        for c in candidates_from(resp):
            if c.report_type == "broker" and not relevant(c, name, symbol):
                continue
            found.setdefault(c.url, c)
    if industry:
        for q in industry_queries(industry):
            resp = client.search(q)
            runs += 1
            if resp.status != "ok":
                break
            for c in candidates_from(resp, want="industry"):
                found.setdefault(c.url, c)
    return "ok", list(found.values()), runs
