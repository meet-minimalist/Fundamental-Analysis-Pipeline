"""Search inside the documents of one company: semantic (pgvector) + keyword (PostgreSQL full text).

``search(session, isin, "auditor resigned")`` returns ``SearchHit`` items with page ranges.
Mode ``hybrid`` (default) merges both rankings with reciprocal rank fusion; without a
reachable embedding model it falls back to keyword search.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core.logging import get_logger
from stockintel.llm.base import LLM, LLMError

log = get_logger(__name__)


@dataclass
class SearchHit:
    chunk_id: int
    document_id: int
    page_from: int
    page_to: int
    section_type: str | None
    doc_type: str
    text: str
    score: float
    source: str  # semantic | keyword | hybrid


def _base_query(session: Session, isin: str, doc_types: Sequence[str] | None, section_types: Sequence[str] | None):
    stmt = (
        select(m.Chunk, m.Document.doc_type, m.DocumentSection.section_type)
        .join(m.Document, m.Document.id == m.Chunk.document_id)
        .join(m.Company, m.Company.id == m.Document.company_id)
        .outerjoin(m.DocumentSection, m.DocumentSection.id == m.Chunk.section_id)
        .where(m.Company.isin == isin)
    )
    if doc_types:
        stmt = stmt.where(m.Document.doc_type.in_(list(doc_types)))
    if section_types:
        stmt = stmt.where(m.DocumentSection.section_type.in_(list(section_types)))
    return stmt


def keyword_search(
    session: Session, isin: str, query: str, *, k: int = 10,
    doc_types: Sequence[str] | None = None, section_types: Sequence[str] | None = None,
) -> list[SearchHit]:
    tsv = func.to_tsvector("english", m.Chunk.text)
    tsq = func.plainto_tsquery("english", query)
    rank = func.ts_rank_cd(tsv, tsq).label("rank")
    stmt = _base_query(session, isin, doc_types, section_types).add_columns(rank).where(tsv.op("@@")(tsq))
    rows = session.execute(stmt.order_by(rank.desc()).limit(k)).all()
    return [_hit(c, dt, st, float(r), "keyword") for c, dt, st, r in rows]


def semantic_search(
    session: Session, isin: str, query: str, llm: LLM, *, k: int = 10,
    doc_types: Sequence[str] | None = None, section_types: Sequence[str] | None = None,
) -> list[SearchHit]:
    vec = llm.embed([query])[0]
    dist = m.Chunk.embedding.cosine_distance(vec).label("dist")
    stmt = (
        _base_query(session, isin, doc_types, section_types)
        .add_columns(dist)
        .where(m.Chunk.embedding.is_not(None))
        .order_by(dist)
        .limit(k)
    )
    rows = session.execute(stmt).all()
    return [_hit(c, dt, st, 1.0 - float(d), "semantic") for c, dt, st, d in rows]


def search(
    session: Session, isin: str, query: str, *, k: int = 10, mode: str = "hybrid", llm: LLM | None = None,
    doc_types: Sequence[str] | None = None, section_types: Sequence[str] | None = None,
) -> list[SearchHit]:
    """Search one company's chunks. mode: hybrid | semantic | keyword."""
    kw: list[SearchHit] = []
    sem: list[SearchHit] = []
    if mode in ("hybrid", "keyword"):
        kw = keyword_search(session, isin, query, k=k * 2, doc_types=doc_types, section_types=section_types)
    if mode in ("hybrid", "semantic") and llm is not None:
        try:
            sem = semantic_search(session, isin, query, llm, k=k * 2, doc_types=doc_types, section_types=section_types)
        except LLMError as exc:
            log.info("Semantic search not available (%s); keyword results only", exc)
    if mode == "keyword" or not sem:
        return kw[:k]
    if mode == "semantic" or not kw:
        return sem[:k]
    return fuse([sem, kw], k=k)


def fuse(rankings: Sequence[Sequence[SearchHit]], *, k: int = 10, c: int = 60) -> list[SearchHit]:
    """Reciprocal rank fusion of several result lists."""
    scores: dict[int, float] = {}
    hits: dict[int, SearchHit] = {}
    for ranking in rankings:
        for rank, h in enumerate(ranking):
            scores[h.chunk_id] = scores.get(h.chunk_id, 0.0) + 1.0 / (c + rank + 1)
            hits.setdefault(h.chunk_id, h)
    ordered = sorted(scores, key=lambda cid: -scores[cid])[:k]
    out = []
    for cid in ordered:
        h = hits[cid]
        out.append(SearchHit(**{**h.__dict__, "score": round(scores[cid], 5), "source": "hybrid"}))
    return out


def _hit(c: m.Chunk, doc_type: str, section_type: str | None, score: float, source: str) -> SearchHit:
    return SearchHit(
        chunk_id=c.id, document_id=c.document_id, page_from=c.page_from, page_to=c.page_to,
        section_type=section_type, doc_type=doc_type, text=c.text, score=round(score, 5), source=source,
    )
