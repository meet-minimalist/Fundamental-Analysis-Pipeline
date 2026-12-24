from __future__ import annotations

from datetime import date

import httpx
import pymupdf
import pytest
from sqlalchemy import func, select

from stockintel.core import http as h
from stockintel.core import models as mdl
from stockintel.core.contracts import FilingRef
from stockintel.core.http import HttpClient
from stockintel.core.storage import Storage

pytestmark = pytest.mark.db

ISIN = "INE0DOCS0002"

PAGES = [
    "Contents\nBoard's Report 2\nIndependent Auditor's Report 4",
    "BOARD'S REPORT\nDear Members, your Directors present the annual report. Gearbox orders grew strongly.",
    "Board's Report (Contd.)\nThe Board recommends a dividend of Rs. 2 per share.",
    "INDEPENDENT AUDITOR'S REPORT\nTo the Members of Docs Test Limited\nReport on the Audit of the Standalone Financial Statements\nOpinion\nIn our opinion the statements give a true and fair view.",
    "Balance Sheet as at March 31, 2026\nEquity and liabilities\nTotal assets 100",
]


def pdf_bytes() -> bytes:
    doc = pymupdf.open()
    for text in PAGES:
        page = doc.new_page()
        y = 72
        for line in text.split("\n"):
            page.insert_text((72, y), line, fontsize=10)
            y += 14
    return doc.tobytes()


class EmbedLLM:
    embedding_model = "fake-embed"

    def is_available(self, task=None):
        return True

    def embed(self, texts, batch_size=16):
        return [[1.0 if "gearbox" in t.lower() else 0.0] + [0.0] * 1023 for t in texts]


@pytest.fixture(autouse=True)
def _robots():
    h._Robots._cache.clear()
    yield


def http_client(body: bytes, counter: list[int]) -> HttpClient:
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        counter.append(1)
        return httpx.Response(200, content=body, headers={"content-type": "application/pdf"})

    return HttpClient("nse", transport=httpx.MockTransport(handler), min_interval=0, max_retries=0)


def test_process_document_end_to_end(db_session, tmp_path):
    from stockintel.documents.search import keyword_search, search
    from stockintel.documents.service import process_document

    company = mdl.Company(isin=ISIN, name="Docs Test Limited", tier="C")
    db_session.add(company)
    db_session.flush()
    ref = FilingRef(url="https://nsearchives.nseindia.in/annual_reports/AR_test.pdf", doc_type="annual_report",
                    source="nse", isin=ISIN, title="Annual Report FY26", period_end=date(2026, 3, 31), period_type="FY")
    calls: list[int] = []
    body = pdf_bytes()
    st = Storage(tmp_path)
    res = process_document(ref, ISIN, session=db_session, storage=st, http=http_client(body, calls), llm=EmbedLLM())
    assert res.status == "processed" and res.pages == 5 and res.chunks >= 1 and res.embedded == res.chunks
    types = {s.section_type for s in res.sections}
    assert {"directors_report", "auditor_report_standalone", "balance_sheet_standalone"} <= types
    doc = db_session.get(mdl.Document, res.document_id)
    assert doc.parse_status == "parsed" and doc.company_id == company.id and doc.pages == 5 and doc.text_path
    n_sections = db_session.scalar(select(func.count()).select_from(mdl.DocumentSection).where(mdl.DocumentSection.document_id == doc.id))
    assert n_sections == len(res.sections)

    # same URL again: no download
    again = process_document(ref, ISIN, session=db_session, storage=st, http=http_client(body, calls), llm=EmbedLLM())
    assert again.status == "duplicate" and again.document_id == doc.id and len(calls) == 1
    # same content from another URL: downloaded, but not stored twice
    ref2 = ref.model_copy(update={"url": "https://nsearchives.nseindia.in/annual_reports/AR_copy.pdf"})
    dup = process_document(ref2, ISIN, session=db_session, storage=st, http=http_client(body, calls), llm=EmbedLLM())
    assert dup.status == "duplicate" and dup.document_id == doc.id
    # forced re-run replaces sections and chunks (idempotent)
    forced = process_document(ref, ISIN, session=db_session, storage=st, http=http_client(body, calls), llm=EmbedLLM(), force=True)
    assert forced.document_id == doc.id
    n_chunks = db_session.scalar(select(func.count()).select_from(mdl.Chunk).where(mdl.Chunk.document_id == doc.id))
    assert n_chunks == forced.chunks

    hits = keyword_search(db_session, ISIN, "dividend")
    assert hits and hits[0].page_from <= 3 <= hits[0].page_to
    sem = search(db_session, ISIN, "gearbox orders", llm=EmbedLLM(), mode="semantic", k=1)
    assert sem and "gearbox" in sem[0].text.lower()
    both = search(db_session, ISIN, "dividend", llm=EmbedLLM(), k=3)
    assert both and both[0].source in ("hybrid", "keyword", "semantic")


def test_resplit_replaces_sections_and_keeps_chunks(db_session, tmp_path):
    from stockintel.documents.service import process_document, resplit_document

    db_session.add(mdl.Company(isin=ISIN, name="Docs Test Limited", tier="C"))
    db_session.flush()
    ref = FilingRef(url="https://nsearchives.nseindia.in/annual_reports/AR_resplit.pdf", doc_type="annual_report",
                    source="nse", isin=ISIN, title="Annual Report FY26", period_end=date(2026, 3, 31), period_type="FY")
    res = process_document(ref, ISIN, session=db_session, storage=Storage(tmp_path), http=http_client(pdf_bytes(), []),
                           llm=EmbedLLM())
    assert resplit_document(db_session, res.document_id) is False  # nothing changed

    where = mdl.DocumentSection.document_id == res.document_id
    db_session.execute(mdl.DocumentSection.__table__.update().where(where).values(page_to=99))
    assert resplit_document(db_session, res.document_id) is True
    ids = set(db_session.scalars(select(mdl.DocumentSection.id).where(where)))
    chunks = db_session.scalars(select(mdl.Chunk).where(mdl.Chunk.document_id == res.document_id)).all()
    assert len(chunks) == res.chunks and all(c.embedding is not None for c in chunks)
    assert {c.section_id for c in chunks if c.section_id} <= ids and any(c.section_id for c in chunks)
