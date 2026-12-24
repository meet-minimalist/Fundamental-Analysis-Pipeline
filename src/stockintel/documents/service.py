"""End-to-end document processing: fetch -> parse -> classify -> sections -> chunks (-> embeddings).

``process_document(ref, isin)`` writes ``document``, ``document_section`` and ``chunk`` rows
(these tables belong to the documents package). It is idempotent:

* the same URL that was already parsed is not downloaded again (unless ``force=True``);
* the same file content (SHA-256) is not stored twice;
* sections and chunks of a document are replaced on every run.

Embeddings are computed only when the embedding server answers (``llm.is_available``);
``embed_document`` can add them later.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core.contracts import DocType, FilingRef, ParsedDocument, ParseStatus, SectionRecord
from stockintel.core.db import session_scope
from stockintel.core.http import HttpClient
from stockintel.core.logging import get_logger
from stockintel.core.storage import Storage
from stockintel.documents.chunks import ChunkDraft, embed_chunks, make_chunks
from stockintel.documents.classify import classify_document
from stockintel.documents.fetch import FetchedFile, fetch_filing
from stockintel.documents.parse import load_parsed, parse_file, save_parsed
from stockintel.documents.sections import split_sections
from stockintel.llm.base import LLM, LLMError

log = get_logger(__name__)

SECTIONED_TYPES = {DocType.ANNUAL_REPORT.value}
MIME = {"pdf": "application/pdf", "zip": "application/zip", "xml": "application/xml", "html": "text/html", "txt": "text/plain"}


@dataclass
class ProcessResult:
    document_id: int | None
    status: str  # processed | duplicate | skipped | failed
    doc_type: str | None = None
    sha256: str | None = None
    pages: int = 0
    scanned_pages: list[int] = field(default_factory=list)
    sections: list[SectionRecord] = field(default_factory=list)
    chunks: int = 0
    embedded: int = 0
    timings: dict[str, float] = field(default_factory=dict)
    note: str = ""
    related_document_ids: list[int] = field(default_factory=list)


def _company(session: Session, isin: str | None) -> tuple[int | None, bool | None]:
    if not isin:
        return None, None
    row = session.execute(
        select(m.Company.id, m.Company.tier, m.Company.is_watchlist, m.Company.in_pilot).where(m.Company.isin == isin)
    ).first()
    if row is None:
        return None, None
    return row[0], bool(row[1] == "C" or row[2] or row[3])


def process_document(
    ref: FilingRef,
    isin: str | None = None,
    *,
    session: Session | None = None,
    storage: Storage | None = None,
    http: HttpClient | None = None,
    llm: LLM | None = None,
    deep: bool = False,
    embed: bool | None = None,
    force: bool = False,
) -> ProcessResult:
    """Process one filing end to end. ``embed=None`` = embed when the LLM server answers."""
    if session is None:
        with session_scope() as s:
            return process_document(
                ref, isin, session=s, storage=storage, http=http, llm=llm, deep=deep, embed=embed, force=force
            )
    storage = storage or Storage()
    isin = isin or ref.isin
    company_id, deep_tier = _company(session, isin)
    company_key = isin or "_unknown"

    if not force:
        known = session.execute(
            select(m.Document.id, m.Document.doc_type).where(
                m.Document.source_url == ref.url, m.Document.parse_status == ParseStatus.PARSED.value
            )
        ).first()
        if known is not None:
            return ProcessResult(known[0], "duplicate", doc_type=known[1], note="URL already processed")

    def exists(sha: str) -> int | None:
        return session.execute(select(m.Document.id).where(m.Document.sha256 == sha)).scalar_one_or_none()

    t0 = time.monotonic()
    fetched = fetch_filing(ref, company_key, storage=storage, http=http, exists=None if force else exists, deep_tier=deep_tier)
    timings = {"fetch_s": round(time.monotonic() - t0, 3)}
    primary = fetched.primary
    if primary is None:
        return ProcessResult(None, "skipped", note="download has no usable file", timings=timings)
    if primary.duplicate_of is not None and not force:
        return ProcessResult(primary.duplicate_of, "duplicate", sha256=primary.sha256, note="same file content", timings=timings)

    result = process_file(
        session, primary, ref, company_id=company_id, company_key=company_key, storage=storage,
        llm=llm, deep=deep, embed=embed, container_sha=fetched.container.sha256 if fetched.container is not primary else None,
    )
    result.timings = {**timings, **result.timings}
    # other files of a ZIP become their own documents (parsed when they are PDF/HTML)
    for other in fetched.files:
        if other is primary or (other.duplicate_of is not None and not force):
            continue
        sub_ref = ref.model_copy(update={"title": f"{ref.title or ''} [{other.name}]".strip()})
        sub = process_file(session, other, sub_ref, company_id=company_id, company_key=company_key,
                           storage=storage, llm=llm, deep=deep, embed=embed, container_sha=fetched.container.sha256)
        if sub.document_id:
            result.related_document_ids.append(sub.document_id)
    if not fetched.keep_raw:
        fetched.discard_raw(storage)
        ids = [result.document_id, *result.related_document_ids]
        session.execute(m.Document.__table__.update().where(m.Document.id.in_([i for i in ids if i])).values(raw_path=None))
    return result


def _upsert_document(session: Session, f: FetchedFile, ref: FilingRef, company_id: int | None, meta: dict[str, Any]) -> int:
    doc = session.execute(select(m.Document).where(m.Document.sha256 == f.sha256)).scalar_one_or_none()
    if doc is None:
        doc = m.Document(sha256=f.sha256)
        session.add(doc)
    doc.company_id = company_id
    doc.doc_type = ref.doc_type
    doc.source = ref.source
    doc.source_url = ref.url
    doc.title = ref.title
    doc.published_at = ref.published_at
    doc.period_end = ref.period_end
    doc.period_type = ref.period_type
    doc.mime = MIME.get(f.ext, f.ext)
    doc.size_bytes = f.size
    doc.raw_path = str(f.path) if Path(f.path).exists() else None
    doc.parse_status = ParseStatus.PENDING.value
    doc.meta = {**(doc.meta or {}), **meta}
    session.flush()
    return doc.id


def process_file(
    session: Session,
    f: FetchedFile,
    ref: FilingRef,
    *,
    company_id: int | None,
    company_key: str,
    storage: Storage,
    llm: LLM | None = None,
    deep: bool = False,
    embed: bool | None = None,
    container_sha: str | None = None,
    parsed: ParsedDocument | None = None,
) -> ProcessResult:
    """Parse one stored file and write its document, sections and chunks."""
    timings: dict[str, float] = {}
    meta: dict[str, Any] = {"file_name": f.name, **({"container_sha256": container_sha} if container_sha else {}), **ref.meta}
    doc_id = _upsert_document(session, f, ref, company_id, meta)
    doc = session.get(m.Document, doc_id)
    assert doc is not None

    if f.ext in ("xml", "xbrl"):
        doc.parse_status = ParseStatus.SKIPPED.value
        doc.meta = {**doc.meta, "note": "XBRL/XML is parsed by the xbrl package"}
        return ProcessResult(doc_id, "skipped", doc_type=doc.doc_type, sha256=f.sha256, note="xml")

    t0 = time.monotonic()
    parsed = parsed or parse_file(f.path, deep=deep)
    timings["parse_s"] = round(time.monotonic() - t0, 3)
    status = parsed.meta.get("status", ParseStatus.FAILED.value)
    doc.parser = parsed.parser
    doc.pages = len(parsed.pages)
    scanned = [p.number for p in parsed.pages if p.is_scanned]
    doc.is_scanned = bool(parsed.pages) and len(scanned) > len(parsed.pages) / 2
    if not parsed.pages:
        doc.parse_status = ParseStatus.FAILED.value if status != ParseStatus.SKIPPED.value else status
        doc.meta = {**doc.meta, "error": parsed.meta.get("error")}
        return ProcessResult(doc_id, "failed", doc_type=doc.doc_type, sha256=f.sha256, note=str(parsed.meta.get("error")), timings=timings)

    if doc.doc_type in (DocType.OTHER.value, "", None):
        cls = classify_document(parsed, title=ref.title, llm=llm)
        doc.doc_type = cls.doc_type
        doc.meta = {**doc.meta, "classification": {"method": cls.method, "confidence": cls.confidence, "reason": cls.reason}}

    text_path = save_parsed(parsed, company_key=company_key, doc_type=doc.doc_type, sha256=f.sha256, storage=storage)
    doc.text_path = str(text_path)

    t0 = time.monotonic()
    sections = split_sections(parsed) if doc.doc_type in SECTIONED_TYPES else []
    timings["sections_s"] = round(time.monotonic() - t0, 3)
    section_ids = replace_sections(session, doc_id, sections)

    t0 = time.monotonic()
    drafts = make_chunks([p.text for p in parsed.pages], sections)
    vectors: list[list[float]] | None = None
    embed_model = None
    if embed is not False and drafts:
        llm_obj = llm
        if llm_obj is None:
            from stockintel.llm.gateway import get_llm

            llm_obj = get_llm()
        available = embed is True or getattr(llm_obj, "is_available", lambda _t=None: True)(None)
        if available:
            try:
                vectors = embed_chunks(drafts, llm_obj)
                embed_model = getattr(llm_obj, "embedding_model", None)
            except LLMError as exc:
                log.warning("Embeddings skipped for document %s: %s", doc_id, exc)
    replace_chunks(session, doc_id, drafts, section_ids, vectors, embed_model)
    timings["chunks_s"] = round(time.monotonic() - t0, 3)

    doc.parse_status = status if status in {s.value for s in ParseStatus} else ParseStatus.PARSED.value
    doc.meta = {
        **doc.meta,
        "scanned_pages": scanned,
        "ocr_pages": parsed.meta.get("ocr_pages", []),
        "timings": {**parsed.meta.get("timings", {}), **timings},
        **({"parse_errors": parsed.meta["errors"][:10]} if parsed.meta.get("errors") else {}),
    }
    session.flush()
    return ProcessResult(
        doc_id, "processed", doc_type=doc.doc_type, sha256=f.sha256, pages=len(parsed.pages), scanned_pages=scanned,
        sections=sections, chunks=len(drafts), embedded=len(vectors or []), timings=timings,
    )


def replace_sections(session: Session, document_id: int, sections: Sequence[SectionRecord]) -> list[int]:
    session.execute(m.Chunk.__table__.update().where(m.Chunk.document_id == document_id).values(section_id=None))
    session.execute(delete(m.DocumentSection).where(m.DocumentSection.document_id == document_id))
    ids = []
    for s in sections:
        row = m.DocumentSection(
            document_id=document_id, section_type=s.section_type, title=s.title,
            page_from=s.page_from, page_to=s.page_to, confidence=s.confidence, meta={},
        )
        session.add(row)
        session.flush()
        ids.append(row.id)
    return ids


def resplit_document(session: Session, document_id: int) -> bool:
    """Run the current section splitter on a stored document. Returns True if the sections changed.

    Chunks and their embeddings stay; only their section links are written again."""
    from stockintel.documents.chunks import leaf_section

    doc = session.get(m.Document, document_id)
    if doc is None or not doc.text_path or doc.doc_type not in SECTIONED_TYPES:
        return False
    sections = split_sections(load_parsed(doc.text_path))
    old = session.execute(
        select(m.DocumentSection.section_type, m.DocumentSection.page_from, m.DocumentSection.page_to)
        .where(m.DocumentSection.document_id == document_id)
    ).all()
    if sorted(map(tuple, old)) == sorted((x.section_type, x.page_from, x.page_to) for x in sections):
        return False
    ids = replace_sections(session, document_id, sections)
    for c in session.execute(select(m.Chunk).where(m.Chunk.document_id == document_id)).scalars():
        k = leaf_section(c.page_from, sections)
        c.section_id = ids[k] if k is not None else None
    session.flush()
    return True


def replace_chunks(
    session: Session, document_id: int, drafts: Sequence[ChunkDraft], section_ids: Sequence[int],
    vectors: Sequence[Sequence[float]] | None = None, embedding_model: str | None = None,
) -> int:
    session.execute(delete(m.Chunk).where(m.Chunk.document_id == document_id))
    rows = []
    for i, d in enumerate(drafts):
        rows.append(
            m.Chunk(
                document_id=document_id,
                section_id=section_ids[d.section_index] if d.section_index is not None and d.section_index < len(section_ids) else None,
                seq=d.seq, page_from=d.page_from, page_to=d.page_to, text=d.text, token_count=d.token_count,
                embedding=list(vectors[i]) if vectors else None, embedding_model=embedding_model if vectors else None,
            )
        )
    session.add_all(rows)
    session.flush()
    return len(rows)


def embed_document(session: Session, document_id: int, llm: LLM, *, only_missing: bool = True) -> int:
    """Add embeddings to the chunks of a document (for example after the LLM server was installed)."""
    stmt = select(m.Chunk).where(m.Chunk.document_id == document_id).order_by(m.Chunk.seq)
    if only_missing:
        stmt = stmt.where(m.Chunk.embedding.is_(None))
    chunks = list(session.execute(stmt).scalars())
    if not chunks:
        return 0
    vectors = llm.embed([c.text for c in chunks])
    model = getattr(llm, "embedding_model", None)
    for c, v in zip(chunks, vectors, strict=True):
        c.embedding = list(v)
        c.embedding_model = model
    session.flush()
    return len(chunks)


def load_document_pages(session: Session, document_id: int) -> tuple[m.Document, ParsedDocument, list[SectionRecord]]:
    """Stored pages and sections of a document (for extractors)."""
    doc = session.get(m.Document, document_id)
    if doc is None:
        raise LookupError(f"document {document_id} not found")
    if not doc.text_path:
        raise LookupError(f"document {document_id} has no parsed text (status {doc.parse_status})")
    parsed = load_parsed(doc.text_path)
    rows = session.execute(
        select(m.DocumentSection).where(m.DocumentSection.document_id == document_id).order_by(m.DocumentSection.page_from)
    ).scalars()
    sections = [
        SectionRecord(section_type=r.section_type, title=r.title, page_from=r.page_from, page_to=r.page_to, confidence=r.confidence)
        for r in rows
    ]
    return doc, parsed, sections
