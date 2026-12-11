"""Third-party research for one company: search (SearXNG) -> fetch allowed PDFs -> extract -> save.

``discover(isin)`` returns a summary dict with ``status``:

* ``unavailable`` - SearXNG does not answer (nothing else is done)
* ``ok``          - search ran; ``saved`` reports were stored (``third_party_report``)

PDFs go through ``documents.service.process_document`` (doc_type ``broker_report`` /
``industry_report``; stored privately under DATA_ROOT). Rating, target price and thesis come from
the ``ThirdPartyExtractor`` (evidence rule). Without an LLM the report row is saved with title,
publisher and URL only (summary pending).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.contracts import DocType, FilingRef, ThirdPartyReportRecord
from stockintel.core.db import session_scope
from stockintel.core.http import HttpClient
from stockintel.core.logging import get_logger
from stockintel.llm.base import LLM
from stockintel.thirdparty.discovery import Candidate, discover_candidates
from stockintel.thirdparty.searxng import SearxngClient

log = get_logger(__name__)

MAX_FETCH_PER_RUN = 5
DOCUMENT_SOURCE = "thirdparty"
# TODO(shared): add a ``thirdparty_web`` source to config/sources.yaml (min_interval 5 s, respect_robots true);
# until then the generic ``news_rss`` source settings are used with stricter values.
WEB_SOURCE = "news_rss"


def web_client() -> HttpClient:
    """Polite client for third-party sites: robots.txt on, 5 s between requests, one retry."""
    return HttpClient(WEB_SOURCE, respect_robots=True, min_interval=5.0, max_retries=1,
                      headers={"Accept": "application/pdf,*/*;q=0.8"})


def _known_urls(session: Session, urls: list[str]) -> set[str]:
    if not urls:
        return set()
    T = m.ThirdPartyReport
    return {u for (u,) in session.execute(select(T.url).where(T.url.in_(urls)))}


def _llm_or_none(llm: LLM | None) -> LLM | None:
    if llm is not None:
        return llm
    try:
        from stockintel.llm.gateway import get_llm

        g = get_llm()
        return g if g.is_available("extract") else None
    except Exception:
        return None


def process_candidate(session: Session, cand: Candidate, company: m.Company, *, llm: LLM | None,
                      http: HttpClient | None) -> ThirdPartyReportRecord | None:
    """Fetch one PDF, extract facts (when an LLM is there) and return the record to save."""
    from stockintel.documents.service import process_document
    from stockintel.extract.base import ExtractionInput, persist_facts
    from stockintel.thirdparty.extractor import ThirdPartyExtractor, summarize_facts

    doc_type = DocType.BROKER_REPORT.value if cand.report_type == "broker" else DocType.INDUSTRY_REPORT.value
    isin = company.isin if cand.report_type == "broker" else None
    ref = FilingRef(url=cand.url, doc_type=doc_type, source=DOCUMENT_SOURCE, isin=isin, title=cand.title[:300],
                    meta={"publisher": cand.publisher, "query": cand.query, "private": True})
    res = process_document(ref, isin, session=session, http=http, embed=False)
    if not res.document_id:
        log.info("third party: %s not stored (%s)", cand.url, res.note or res.status)
        return None
    info: dict[str, Any] = {"rating": None, "target_price": None, "summary": None}
    if llm is not None and cand.report_type == "broker":
        inp = ExtractionInput.from_db(session, res.document_id)
        inp.company_name = company.name
        result = ThirdPartyExtractor().run(inp, llm)
        if company.id:
            persist_facts(session, result, company_id=company.id, document_id=res.document_id)
        info = summarize_facts(result.facts)
    elif llm is not None:
        info["summary"] = None  # industry reports: summary by a later module (market position)
    return ThirdPartyReportRecord(
        isin=isin, industry_key=company.industry_basic if cand.report_type == "industry" else None,
        publisher=cand.publisher, report_type=cand.report_type, title=(cand.title or cand.url)[:500], url=cand.url,
        published_on=None, rating=info["rating"], target_price=info["target_price"], summary=info["summary"],
    )


def discover(isin: str, *, client: SearxngClient | None = None, llm: LLM | None = None,
             http: HttpClient | None = None, max_fetch: int = MAX_FETCH_PER_RUN) -> dict[str, Any]:
    """Find, fetch and summarise third-party reports for one company. See module docstring."""
    out: dict[str, Any] = {"isin": isin, "as_of": date.today().isoformat(), "status": "ok", "queries": 0,
                           "candidates": 0, "fetched": 0, "saved": 0, "errors": []}
    with session_scope() as s:
        company = s.scalar(select(m.Company).where(m.Company.isin == isin))
        if company is None:
            return {**out, "status": "error", "errors": [f"unknown ISIN {isin}"]}
        name, symbol, industry = company.name, company.primary_symbol, company.industry_basic
    own_client = client is None
    client = client or SearxngClient()
    try:
        status, cands, runs = discover_candidates(client, name, symbol, industry)
    finally:
        if own_client:
            client.close()
    out.update(status=status, queries=runs, candidates=len(cands))
    if status != "ok" and not cands:
        out["note"] = "SearXNG is not reachable; third-party discovery skipped" if status == "unavailable" else \
            "SearXNG answered with an error"
        return out
    llm = _llm_or_none(llm)
    out["llm"] = llm is not None
    own_http = http is None
    http = http or web_client()
    try:
        with session_scope() as s:
            company = s.scalar(select(m.Company).where(m.Company.isin == isin))
            new = [c for c in cands if c.url not in _known_urls(s, [c.url for c in cands])][:max_fetch]
            records = []
            for cand in new:
                try:
                    with s.begin_nested():
                        rec = process_candidate(s, cand, company, llm=llm, http=http)
                    out["fetched"] += 1
                    if rec is not None:
                        records.append(rec)
                except Exception as exc:  # one bad PDF must not stop the others
                    log.warning("third party: %s failed: %s", cand.url, exc)
                    out["errors"].append(f"{cand.url}: {type(exc).__name__}: {exc}"[:300])
            if records:
                out["saved"] = repo.save_third_party_reports(s, records)
    finally:
        if own_http:
            http.close()
    return out
