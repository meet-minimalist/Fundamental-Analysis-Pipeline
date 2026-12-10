"""Evidence validator: is the quote of an LLM fact really in the document, on the cited page?

Rules (in this order):

1. Normalise quote and page text: Unicode NFKC (ligatures), soft hyphens, end-of-line
   hyphenation ("manu-\\nfacturing" -> "manufacturing"), curly quotes and dash characters,
   bullets, whitespace and case.
2. Fuzzy match (rapidfuzz ``partial_ratio``, default threshold 90) on the cited page
   (also across the boundary to the next page), then on page +/- 1, then on the whole document.
   A match on another page corrects the page number.
3. Every number in the quote must appear on the matched page (commas ignored), so a model
   cannot change a figure and still pass the fuzzy match.
4. A quote with an ellipsis ("..." or "…") is split; each part must match on the same page.

No match -> the fact is rejected (``ok=False``).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from rapidfuzz import fuzz

from stockintel.core.contracts import Evidence, ExtractedFactRecord

DEFAULT_THRESHOLD = 90.0
MIN_QUOTE_CHARS = 12

_QUOTE_CHARS = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'", "`": "'", "´": "'",
        "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
        "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "―": "-",
        "−": "-", "﹣": "-", "－": "-",
        "­": "", "​": "", "﻿": "",
        "•": " ", "●": " ", "▪": " ", "■": " ", "": " ", "": " ", "➢": " ",
        " ": " ",
    }
)
_EOL_HYPHEN = re.compile(r"(\w)-[ \t]*\r?\n[ \t]*(\w)")
_SPACE_DASH = re.compile(r"\s*-\s*")
_WS = re.compile(r"\s+")
_ELLIPSIS = re.compile(r"\.\s*\.\s*\.+|…")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def normalize_text(text: str) -> str:
    """Normalise text for fuzzy comparison (see module docstring)."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.translate(_QUOTE_CHARS)
    s = _EOL_HYPHEN.sub(r"\1\2", s)
    s = _SPACE_DASH.sub("-", s)
    s = _WS.sub(" ", s)
    return s.strip().lower()


def numbers_in(text: str) -> list[str]:
    """Numbers in a text, commas removed: '1,23,456.70' -> '123456.70'."""
    out = []
    for m in _NUMBER.finditer(text):
        tok = m.group(0).rstrip(",").replace(",", "")
        if tok:
            out.append(tok)
    return out


def _number_keys(tokens: Sequence[str]) -> tuple[set[str], set[Decimal]]:
    strings, values = set(tokens), set()
    for t in tokens:
        try:
            values.add(Decimal(t))
        except InvalidOperation:
            pass
    return strings, values


@dataclass(frozen=True)
class EvidenceResult:
    ok: bool
    corrected_page: int | None  # page where the quote was found (may differ from the cited page)
    score: float  # best fuzzy score 0-100
    note: str
    matched_text: str | None = None  # normalised text span that matched

    @property
    def page_changed(self) -> bool:
        return "page corrected" in self.note


class _Pages:
    """Lazy cache of normalised page texts (index 0 = page 1)."""

    def __init__(self, pages: Sequence[str]):
        self.raw = pages
        self._norm: dict[int, str] = {}

    def __len__(self) -> int:
        return len(self.raw)

    def norm(self, page: int) -> str:
        if page not in self._norm:
            self._norm[page] = normalize_text(self.raw[page - 1] or "")
        return self._norm[page]

    def valid(self, page: int | None) -> bool:
        return page is not None and 1 <= page <= len(self.raw)


def _fragments(quote_norm: str) -> list[str]:
    parts = [p.strip(" .,;:-") for p in _ELLIPSIS.split(quote_norm)]
    parts = [p for p in parts if len(p) >= 8]
    return parts or [quote_norm]


def _score(frags: list[str], text: str) -> tuple[float, str | None]:
    if not text:
        return 0.0, None
    worst, span = 100.0, None
    for frag in frags:
        al = fuzz.partial_ratio_alignment(frag, text)
        if al is None:
            return 0.0, None
        if al.score < worst:
            worst = al.score
        if span is None:
            span = text[al.dest_start : al.dest_end] if len(frag) <= len(text) else text
    return worst, span


def _numbers_ok(quote: str, page_text_norm: str) -> tuple[bool, str | None]:
    q_tokens = numbers_in(quote)
    if not q_tokens:
        return True, None
    strings, values = _number_keys(numbers_in(page_text_norm))
    for tok in q_tokens:
        if tok in strings:
            continue
        try:
            if Decimal(tok) in values:
                continue
        except InvalidOperation:
            pass
        return False, tok
    return True, None


def validate_evidence(
    quote: str,
    page: int | None,
    pages: Sequence[str],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    min_quote_chars: int = MIN_QUOTE_CHARS,
    check_numbers: bool = True,
) -> EvidenceResult:
    """Check ``quote`` against ``pages`` (index 0 = page 1). See the module docstring."""
    q = normalize_text(quote)
    if len(q) < min_quote_chars:
        return EvidenceResult(False, page, 0.0, f"quote too short ({len(q)} characters)")
    if not pages:
        return EvidenceResult(False, page, 0.0, "document has no text")
    doc = _Pages(pages)
    frags = _fragments(q)
    best: tuple[float, int | None, str | None] = (0.0, None, None)

    def accept(p: int, score: float, span: str | None, text_norm: str, note: str) -> EvidenceResult:
        if check_numbers:
            ok, missing = _numbers_ok(q, text_norm)
            if not ok:
                return EvidenceResult(
                    False, p, score, f"number {missing} of the quote is not on page {p}", span
                )
        return EvidenceResult(True, p, score, note, span)

    # 1. the cited page (and the boundary to the next page)
    if doc.valid(page):
        assert page is not None
        text = doc.norm(page)
        score, span = _score(frags, text)
        if score >= threshold:
            return accept(page, score, span, text, "ok")
        best = max(best, (score, page, span), key=lambda b: b[0])
        if doc.valid(page + 1) and _score(frags, doc.norm(page + 1))[0] < threshold:
            joined = f"{text} {doc.norm(page + 1)}"
            score2, span2 = _score(frags, joined)
            if score2 >= threshold:
                return accept(page, score2, span2, joined, "ok (quote continues on the next page)")

    # 2. neighbour pages
    if doc.valid(page):
        assert page is not None
        for p in (page - 1, page + 1):
            if doc.valid(p):
                text = doc.norm(p)
                score, span = _score(frags, text)
                if score >= threshold:
                    return accept(p, score, span, text, f"ok, page corrected from {page} to {p}")
                best = max(best, (score, p, span), key=lambda b: b[0])

    # 3. whole document
    found: list[tuple[float, int, str | None]] = []
    for p in range(1, len(doc) + 1):
        if page is not None and abs(p - page) <= 1:
            continue
        text = doc.norm(p)
        if len(frags) == 1 and len(text) < len(frags[0]) * 0.5:
            continue
        score, span = _score(frags, text)
        if score >= threshold:
            found.append((score, p, span))
        elif score > best[0]:
            best = (score, p, span)
    if found:
        found.sort(key=lambda f: (-f[0], abs(f[1] - (page or f[1]))))
        score, p, span = found[0]
        note = "ok" if page is None else f"ok, page corrected from {page} to {p}"
        result = accept(p, score, span, doc.norm(p), note)
        if result.ok or len(found) == 1:
            return result
        for score, p2, span in found[1:]:  # numbers may only match on another occurrence
            alt = accept(p2, score, span, doc.norm(p2), note.replace(f" to {p}", f" to {p2}"))
            if alt.ok:
                return alt
        return result
    return EvidenceResult(
        False,
        page,
        float(best[0]),
        f"quote not found (best match {best[0]:.0f}% on page {best[1]})" if best[1] else "quote not found",
        best[2],
    )


def validate_fact(
    fact: ExtractedFactRecord, pages: Sequence[str], *, threshold: float = DEFAULT_THRESHOLD
) -> tuple[ExtractedFactRecord, EvidenceResult]:
    """Return a copy of ``fact`` with ``validated``, ``validation_note`` and the corrected page."""
    res = validate_evidence(fact.evidence.quote, fact.evidence.page, pages, threshold=threshold)
    updated = fact.model_copy(
        update={
            "validated": res.ok,
            "validation_note": f"{res.note} (score {res.score:.0f})",
            "evidence": Evidence(quote=fact.evidence.quote, page=res.corrected_page if res.ok else fact.evidence.page),
        }
    )
    return updated, res
