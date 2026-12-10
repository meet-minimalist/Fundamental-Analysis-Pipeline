"""Section-aware text chunks (about 800 tokens, with overlap) and their embeddings.

Chunks do not cross the borders of the most specific section that covers a page, and every
chunk keeps its page range (for evidence links). ``embed_chunks`` gets vectors through the LLM
gateway (embedding model of ``config/llm.yaml``).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from stockintel.core.contracts import SectionRecord
from stockintel.llm.base import LLM
from stockintel.llm.tokens import estimate_tokens

TARGET_TOKENS = 800
OVERLAP_TOKENS = 100


@dataclass
class ChunkDraft:
    seq: int
    page_from: int
    page_to: int
    text: str
    token_count: int
    section_index: int | None  # index in the sections list (most specific section), or None


def leaf_section(page: int, sections: Sequence[SectionRecord]) -> int | None:
    """Index of the smallest section that contains ``page``."""
    best, size = None, None
    for i, s in enumerate(sections):
        if s.page_from <= page <= s.page_to:
            span = s.page_to - s.page_from
            if size is None or span < size:
                best, size = i, span
    return best


def _units(text: str, max_tokens: int) -> list[str]:
    """Paragraphs (blank-line split, else lines); very long units are cut by sentences."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(paras) <= 1:
        paras = [p.strip() for p in text.split("\n") if p.strip()]
    out: list[str] = []
    buf = ""
    for p in paras:  # glue short lines into paragraph-sized units
        if buf and estimate_tokens(buf) + estimate_tokens(p) > 120:
            out.append(buf)
            buf = p
        else:
            buf = f"{buf}\n{p}" if buf else p
    if buf:
        out.append(buf)
    final: list[str] = []
    for u in out:
        if estimate_tokens(u) <= max_tokens:
            final.append(u)
            continue
        sentences = re.split(r"(?<=[.;:])\s+", u)
        piece = ""
        for s in sentences:
            if piece and estimate_tokens(piece) + estimate_tokens(s) > max_tokens:
                final.append(piece)
                piece = s
            else:
                piece = f"{piece} {s}" if piece else s
        if piece:
            final.append(piece)
    return final


def make_chunks(
    pages: Sequence[str],
    sections: Sequence[SectionRecord] | None = None,
    *,
    target_tokens: int = TARGET_TOKENS,
    overlap_tokens: int = OVERLAP_TOKENS,
) -> list[ChunkDraft]:
    """Split page texts (index 0 = page 1) into chunks."""
    sections = list(sections or [])
    # group consecutive pages with the same leaf section
    groups: list[tuple[int | None, list[int]]] = []
    for pno in range(1, len(pages) + 1):
        leaf = leaf_section(pno, sections)
        if groups and groups[-1][0] == leaf:
            groups[-1][1].append(pno)
        else:
            groups.append((leaf, [pno]))
    chunks: list[ChunkDraft] = []
    for leaf, pnos in groups:
        units: list[tuple[int, str]] = []
        for pno in pnos:
            for u in _units(pages[pno - 1] or "", target_tokens):
                units.append((pno, u))
        cur: list[tuple[int, str]] = []
        cur_tokens = 0
        for unit in units:
            t = estimate_tokens(unit[1])
            if cur and cur_tokens + t > target_tokens:
                chunks.append(_draft(len(chunks), cur, leaf))
                # overlap: keep the last units up to overlap_tokens
                keep: list[tuple[int, str]] = []
                kt = 0
                for prev in reversed(cur):
                    pt = estimate_tokens(prev[1])
                    if kt + pt > overlap_tokens:
                        break
                    keep.insert(0, prev)
                    kt += pt
                cur, cur_tokens = keep, kt
            cur.append(unit)
            cur_tokens += t
        if cur:
            chunks.append(_draft(len(chunks), cur, leaf))
    return chunks


def _draft(seq: int, units: list[tuple[int, str]], leaf: int | None) -> ChunkDraft:
    text = "\n".join(u for _, u in units)
    return ChunkDraft(
        seq=seq,
        page_from=min(p for p, _ in units),
        page_to=max(p for p, _ in units),
        text=text,
        token_count=estimate_tokens(text),
        section_index=leaf,
    )


def embed_chunks(chunks: Sequence[ChunkDraft], llm: LLM, *, batch_size: int = 16) -> list[list[float]]:
    """Embedding vectors for the chunks (same order)."""
    texts = [c.text for c in chunks]
    try:
        return llm.embed(texts, batch_size=batch_size)  # type: ignore[call-arg]
    except TypeError:  # an LLM implementation without batch_size
        return llm.embed(texts)
