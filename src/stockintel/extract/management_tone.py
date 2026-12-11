"""Management tone of one earnings-call transcript (module 3).

Steps (code unless noted):

1. ``split_transcript(pages)``: speaker turns from ``Name:`` lines, with page numbers. The
   question-and-answer part starts at the first moderator turn that opens the Q&A ("first
   question", "question-and-answer session"). A speaker that the moderator announces in the Q&A
   is an analyst; the moderator is neither; all other speakers are management.
2. Sentence tone: FinBERT (``config/llm.yaml`` ``tone.model``, CPU, lazy-loaded) gives
   P(positive) - P(negative) per sentence. When the model cannot be downloaded or loaded, the
   **word-list method** is used and ``method`` says so: tone = (positive - negative) /
   (positive + negative) words of a sentence, with a small finance word list in the style of
   Loughran-McDonald (``POSITIVE_WORDS`` / ``NEGATIVE_WORDS``); a negation word in the 3 words
   before a hit flips it. Set ``STOCKINTEL_TONE_FINBERT=0`` to skip FinBERT.
3. Tone of management prepared remarks and of management answers in the Q&A, separately;
   ``tone_score`` = mean over all management sentences (-1 .. +1).
4. Hedging rate = hedging words or phrases (``HEDGES``) per 100 management words.
5. Evasive answers (LLM, with evidence): answers that do not answer the question, deflect, or
   only promise to revert. Skipped (``evasive_checked = False``) when no LLM is available.

Facts (module ``management_tone``): ``tone_summary`` (value: tone_score, remarks_tone,
answers_tone, hedging_rate, evasive_count, period_end, method, ...; the quote is the most
strongly toned management sentence) and one ``evasive_answer`` per evasive answer.
"""

from __future__ import annotations

import os
import re
import statistics
import threading
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from stockintel.core.config import load_yaml
from stockintel.core.contracts import Evidence, ExtractedFactRecord
from stockintel.core.logging import get_logger
from stockintel.extract.base import (
    ExtractionInput,
    ExtractionResult,
    Extractor,
    FactDraft,
    TextWindow,
    register_extractor,
)
from stockintel.llm.base import LLM, LLMError
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

log = get_logger(__name__)

MODULE = "management_tone"
TONE_METHOD_VERSION = "tone-v1"

# --------------------------------------------------------------------------- transcript structure

_SPEAKER_LINE = re.compile(r"^\s*(?P<name>[A-Z][A-Za-z.'’\- ]{1,60}?)\s*:\s*(?P<rest>.*)$")
_NOT_NAMES = re.compile(
    r"^(note|page|source|date|time|subject|ref|dear sir|dear madam|email|website|tel|phone|fax|scrip|symbol|"
    r"isin|cin|regd|registered|corporate office|disclaimer|for|to|from|re|sub|encl|attention|kind attn|"
    r"duration|location|venue|participants?|management|call|conference call|scrip code|nse|bse|encl(osure)?s?|"
    r"registered office|corporate office|visit us at|web|url|mobile|e-?mail id|investor relations?|address)$",
    re.I,
)
_QA_START = re.compile(r"question[- ]and[- ]answer|question\s*&\s*answer|first question|q\s*&\s*a session|"
                       r"begin the question|open the floor|queue for questions|questions? from the line", re.I)
_ANNOUNCE = re.compile(r"(next|first|follow[- ]up)\s+question|question\s+is\s+from|line of|from the line", re.I)


@dataclass
class Turn:
    speaker: str
    page: int
    text: str
    part: str = "remarks"  # remarks | qa
    role: str = "management"  # management | analyst | moderator


@dataclass
class QAPair:
    analyst: str
    question: str
    answer: str
    pages: list[int]


@dataclass
class TranscriptParts:
    turns: list[Turn]
    management: set[str]
    analysts: set[str]
    qa_start_page: int | None
    pairs: list[QAPair] = field(default_factory=list)

    def text(self, part: str | None = None, role: str = "management") -> list[Turn]:
        return [t for t in self.turns if t.role == role and (part is None or t.part == part)]


def _is_moderator(name: str) -> bool:
    return bool(re.search(r"moderator|operator|host|coordinator", name, re.I))


def _clean_name(name: str) -> str:
    name = re.sub(r"\s+", " ", name.replace("’", "'")).strip(" .-")
    return re.sub(r"^(mr|mrs|ms|dr|shri)\.?\s+", "", name, flags=re.I)


def split_transcript(pages: list[str]) -> TranscriptParts:
    """Speaker turns, Q&A start, analysts and management (see module docstring)."""
    turns: list[Turn] = []
    cur: Turn | None = None
    for pno, page in enumerate(pages, start=1):
        for line in (page or "").splitlines():
            mt = _SPEAKER_LINE.match(line)
            name = mt.group("name").strip() if mt else ""
            if mt and 1 <= len(name.split()) <= 6 and not _NOT_NAMES.match(name) \
                    and all(w[0].isupper() for w in name.split()):  # names: every word capitalised
                cur = Turn(_clean_name(name), pno, mt.group("rest").strip())
                turns.append(cur)
                continue
            if cur is None:
                continue
            if cur.page != pno:  # a turn that continues on the next page gets a new piece
                cur = Turn(cur.speaker, pno, "")
                turns.append(cur)
            cur.text = f"{cur.text} {line.strip()}".strip()
    # the cover letter before the first moderator turn is not part of the call
    first_mod = next((i for i, t in enumerate(turns) if _is_moderator(t.speaker)), None)
    if first_mod:
        turns = turns[first_mod:]
    turns = [t for t in turns if not (t.speaker.isupper() and len(t.speaker.split()) == 1 and len(t.speaker) <= 5)
             or _is_moderator(t.speaker)]
    # parts and roles
    qa = False
    qa_start_page = None
    analysts: set[str] = set()
    announce_next = False
    for t in turns:
        if _is_moderator(t.speaker):
            t.role = "moderator"
            if not qa and _QA_START.search(t.text):
                qa, qa_start_page = True, t.page
            announce_next = qa and bool(_ANNOUNCE.search(t.text))
            t.part = "qa" if qa else "remarks"
            continue
        t.part = "qa" if qa else "remarks"
        if announce_next:
            analysts.add(t.speaker)
            announce_next = False
    asks: dict[str, list[bool]] = {}
    for t in turns:
        if t.part == "qa" and t.role != "moderator":
            asks.setdefault(t.speaker, []).append("?" in t.text)
    analysts |= {name for name, qs in asks.items() if len(qs) >= 2 and sum(qs) / len(qs) >= 0.6}
    hosts = _hosts(turns, analysts)
    management: set[str] = set()
    for t in turns:
        if t.role == "moderator":
            continue
        if t.speaker in hosts:
            t.role = "moderator"  # investor-relations host who introduces management
            continue
        if t.speaker in analysts:
            t.role = "analyst"
        else:
            t.role = "management"
            management.add(t.speaker)
    parts = TranscriptParts(turns, management, analysts, qa_start_page)
    parts.pairs = _pairs(turns)
    return parts


_HOST = re.compile(r"(we have with us|joining us|from the management|hand (it |the call )?over to|over to you|"
                   r"request (mr|ms|the management)|opening remarks from)", re.I)


def _hosts(turns: list[Turn], analysts: set[str]) -> set[str]:
    """Speakers who only introduce management (IR firm or broker host) and give no answers."""
    by: dict[str, list[Turn]] = {}
    for t in turns:
        if t.role != "moderator":
            by.setdefault(t.speaker, []).append(t)
    out = set()
    for name, ts in by.items():
        if name in analysts:
            continue
        words = sum(len(t.text.split()) for t in ts)
        if all(t.part == "remarks" for t in ts[:1]) and _HOST.search(ts[0].text) and words < 400 and \
                not any(t.part == "qa" and len(t.text.split()) > 40 for t in ts):
            out.add(name)
    return out


def _pairs(turns: list[Turn]) -> list[QAPair]:
    out: list[QAPair] = []
    q: list[Turn] = []
    a: list[Turn] = []

    def flush() -> None:
        if q and a:
            pages = sorted({t.page for t in q + a})
            out.append(QAPair(q[0].speaker, " ".join(t.text for t in q), " ".join(t.text for t in a), pages))

    for t in turns:
        if t.part != "qa":
            continue
        if t.role == "analyst":
            if a:
                flush()
                q, a = [], []
            q.append(t)
        elif t.role == "management" and q:
            a.append(t)
        elif t.role == "moderator" and a:
            flush()
            q, a = [], []
    flush()
    return out


# --------------------------------------------------------------------------- sentences, hedging

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9“\"'])")


def sentences(text: str, min_words: int = 5) -> list[str]:
    out = []
    for s in _SENT_SPLIT.split(re.sub(r"\s+", " ", text or "").strip()):
        s = s.strip()
        if len(s.split()) >= min_words:
            out.append(s)
    return out


HEDGES: tuple[str, ...] = (
    "may", "might", "could", "possibly", "perhaps", "probably", "uncertain", "uncertainty", "approximately",
    "roughly", "hopefully", "we hope", "we believe", "we think", "i think", "i believe", "depends", "depending",
    "subject to", "difficult to say", "hard to say", "too early", "not sure", "sort of", "kind of", "somewhat",
    "tentative", "tentatively", "likely", "unlikely", "assume", "assuming", "estimate", "anticipate",
    "not in a position", "cannot comment", "can't comment", "visibility is limited", "let us see", "let's see",
    "wait and watch", "fluid",
)
_HEDGE_RX = re.compile(r"\b(" + "|".join(re.escape(h) for h in sorted(HEDGES, key=len, reverse=True)) + r")\b", re.I)
_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*")


def hedging_rate(text: str) -> float | None:
    """Hedging words or phrases per 100 words (None for an empty text)."""
    words = len(_WORD.findall(text or ""))
    if not words:
        return None
    return round(100.0 * len(_HEDGE_RX.findall(text)) / words, 3)


# --------------------------------------------------------------------------- scorers

POSITIVE_WORDS = frozenset(
    ["achieve", "achieved", "achievement", "advantage", "beat", "beneficial", "benefit", "benefited", "best", "better", "boost", "boosted", "confident", "confidence", "encouraging", "enhance", "enhanced", "excellent", "exceed", "exceeded", "expand", "expanded", "expansion", "favourable", "favorable", "gain", "gained", "gains", "good", "great", "grow", "grew", "growing", "growth", "healthy", "high", "higher", "highest", "improve", "improved", "improvement", "improving", "increase", "increased", "increasing", "innovative", "leadership", "momentum", "opportunity", "opportunities", "optimistic", "outperform", "outperformed", "positive", "profitable", "profitability", "progress", "record", "recovery", "robust", "strength", "strengthen", "strong", "stronger", "strongest", "succeed", "success", "successful", "sustainable", "surpass", "tailwind", "tailwinds", "upbeat", "upside", "win", "wins", "won"]
)
NEGATIVE_WORDS = frozenset(
    ["adverse", "adversely", "challenge", "challenges", "challenging", "concern", "concerns", "decline", "declined", "declining", "decrease", "decreased", "delay", "delayed", "delays", "deteriorate", "deteriorated", "difficult", "difficulty", "disappoint", "disappointing", "disruption", "down", "downturn", "drop", "dropped", "fall", "fell", "headwind", "headwinds", "impairment", "lose", "loss", "losses", "lower", "lowest", "miss", "missed", "negative", "pressure", "pressures", "problem", "problems", "risk", "risks", "shortfall", "slow", "slowdown", "slower", "slowing", "soft", "softer", "softness", "stress", "stressed", "tough", "uncertain", "uncertainty", "unfavourable", "unfavorable", "weak", "weaker", "weakness", "worse", "worst", "write-off"]
)
_NEGATORS = frozenset(["not", "no", "never", "without", "hardly", "neither", "nor"])


class ToneScorer(Protocol):
    method: str

    def score(self, texts: list[str]) -> list[float]:
        """Tone of each sentence, -1 (negative) .. +1 (positive)."""
        ...


class WordListScorer:
    """Finance word-list tone (see module docstring). No model, no download."""

    method = "wordlist"

    def __init__(self, note: str | None = None):
        if note:
            self.method = f"wordlist ({note})"[:120]

    def score(self, texts: list[str]) -> list[float]:
        out = []
        for text in texts:
            words = [w.lower() for w in _WORD.findall(text)]
            pos = neg = 0
            for i, w in enumerate(words):
                hit = 1 if w in POSITIVE_WORDS else -1 if w in NEGATIVE_WORDS else 0
                if not hit:
                    continue
                if any(p in _NEGATORS for p in words[max(0, i - 3) : i]):
                    hit = -hit
                pos, neg = (pos + 1, neg) if hit > 0 else (pos, neg + 1)
            out.append(0.0 if pos + neg == 0 else (pos - neg) / (pos + neg))
        return out


class FinBertScorer:
    """FinBERT sentence classifier on CPU (transformers pipeline), loaded on first use."""

    def __init__(self, model: str, device: str = "cpu", batch_size: int = 16):
        from transformers import pipeline  # heavy import: only here

        self.model_name = model
        self.method = f"finbert:{model}"
        self.batch_size = batch_size
        self._pipe = pipeline("text-classification", model=model, top_k=None,
                              device=-1 if device == "cpu" else device, truncation=True, max_length=512)

    def score(self, texts: list[str]) -> list[float]:
        if not texts:
            return []
        out = []
        for res in self._pipe(texts, batch_size=self.batch_size):
            probs = {d["label"].lower(): float(d["score"]) for d in res}
            out.append(probs.get("positive", 0.0) - probs.get("negative", 0.0))
        return out


_SCORER: ToneScorer | None = None
_SCORER_LOCK = threading.Lock()


def get_scorer(loader: Any = None) -> ToneScorer:
    """The process-wide tone scorer: FinBERT, else the word-list fallback (with the reason)."""
    global _SCORER
    with _SCORER_LOCK:
        if _SCORER is not None and loader is None:
            return _SCORER
        cfg = load_yaml("llm").get("tone") or {}
        if os.environ.get("STOCKINTEL_TONE_FINBERT", "1").strip() in ("0", "false", "no"):
            scorer: ToneScorer = WordListScorer("finbert disabled")
        else:
            try:
                scorer = (loader or FinBertScorer)(cfg.get("model", "ProsusAI/finbert"), cfg.get("device", "cpu"))
            except Exception as exc:  # no network, no model files, broken install ...
                log.warning("FinBERT not available (%s); using the word-list tone method", type(exc).__name__)
                scorer = WordListScorer(f"finbert unavailable: {type(exc).__name__}")
        if loader is None:
            _SCORER = scorer
        return scorer


def reset_scorer() -> None:
    global _SCORER
    _SCORER = None


# --------------------------------------------------------------------------- evasive answers (LLM)


class EvasiveAnswer(EvidenceItem):
    analyst: str | None = None
    question: str = Field(description="The question in a few words.")
    kind: Literal["not_answered", "deflection", "will_revert", "partial"]
    reason: str = Field(description="One sentence: why the answer is evasive.")


class EvasiveOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    evasive: list[EvasiveAnswer] = Field(default_factory=list)


EVASIVE_PROMPT = register(
    PromptTemplate(
        name="evasive_answers",
        description="Evasive management answers in the Q&A of an earnings call.",
        system=(
            "You read the question-and-answer part of an earnings-call transcript of an Indian listed company.\n"
            "Find answers by MANAGEMENT that are evasive: the question is not answered (not_answered), the answer "
            "talks about something else (deflection), management only says it will come back later or offline "
            "(will_revert), or only part of a direct question is answered (partial).\n"
            "A refusal to give guidance because of company policy, given with a reason, is not evasive. A clear "
            "'we do not know yet' with a reason is not evasive.\n"
            "The quote must come from the management answer, not from the question.\n\n" + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\nPeriod: {{ period }}\n\n{{ text }}",
    )
)


@register_extractor
class EvasiveAnswerExtractor(Extractor):
    """LLM part of the tone module: reads only the Q&A pages."""

    module = MODULE
    doc_types = ("transcript",)
    output_schema = EvasiveOutput
    prompt = EVASIVE_PROMPT
    max_whole_doc_pages = 60

    def select_ranges(self, inp: ExtractionInput) -> list[tuple[str, str | None, list[int]]]:
        parts = split_transcript(inp.pages)
        start = parts.qa_start_page or 1
        pages = list(range(start, min(len(inp.pages), self.max_whole_doc_pages) + 1))
        return [("qa", None, pages)] if pages else []

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: EvasiveOutput = output
        return [FactDraft("evasive_answer", e.model_dump(exclude={"evidence"}), e.evidence) for e in out.evasive]


# --------------------------------------------------------------------------- whole transcript


@dataclass
class ToneAnalysis:
    tone_score: float | None
    remarks_tone: float | None
    answers_tone: float | None
    hedging_rate: float | None
    method: str
    n_sentences: int
    strongest: tuple[str, int] | None  # (sentence, page) with the largest |tone|
    parts: TranscriptParts

    def value(self, period_end: date | None, evasive_count: int | None) -> dict[str, Any]:
        return {
            "tone_score": self.tone_score, "remarks_tone": self.remarks_tone, "answers_tone": self.answers_tone,
            "hedging_rate": self.hedging_rate, "evasive_count": evasive_count,
            "evasive_checked": evasive_count is not None,
            "period_end": period_end.isoformat() if period_end else None, "method": self.method,
            "n_sentences": self.n_sentences, "management_speakers": sorted(self.parts.management)[:20],
            "analysts": len(self.parts.analysts), "qa_pairs": len(self.parts.pairs),
            "method_version": TONE_METHOD_VERSION,
        }


def _mean(xs: list[float]) -> float | None:
    return round(statistics.fmean(xs), 4) if xs else None


def analyze_tone(pages: list[str], scorer: ToneScorer | None = None) -> ToneAnalysis:
    """Tone and hedging of management in one transcript (no LLM)."""
    scorer = scorer or get_scorer()
    parts = split_transcript(pages)
    items: list[tuple[str, int, str]] = []  # (sentence, page, part)
    for t in parts.text(role="management"):
        items += [(s, t.page, t.part) for s in sentences(t.text)]
    scores = scorer.score([s for s, _, _ in items]) if items else []
    remarks = [v for (_, _, part), v in zip(items, scores, strict=True) if part == "remarks"]
    answers = [v for (_, _, part), v in zip(items, scores, strict=True) if part == "qa"]
    strongest = None
    if items:
        i = max(range(len(items)), key=lambda k: abs(scores[k]))
        strongest = (items[i][0], items[i][1])
    mgmt_text = " ".join(t.text for t in parts.text(role="management"))
    return ToneAnalysis(
        tone_score=_mean(scores), remarks_tone=_mean(remarks), answers_tone=_mean(answers),
        hedging_rate=hedging_rate(mgmt_text), method=scorer.method, n_sentences=len(items), strongest=strongest,
        parts=parts,
    )


def extract_tone(
    inp: ExtractionInput,
    *,
    llm: LLM | None = None,
    use_llm: bool = True,
    scorer: ToneScorer | None = None,
) -> ExtractionResult:
    """Tone facts of one transcript: ``tone_summary`` + ``evasive_answer`` items (LLM, when allowed)."""
    analysis = analyze_tone(inp.pages, scorer)
    evasive = ExtractionResult(MODULE, inp.document_id, analysis.method, TONE_METHOD_VERSION)
    evasive_count: int | None = None
    if use_llm and analysis.parts.pairs:
        try:
            evasive = EvasiveAnswerExtractor().run(inp, llm)
            if not evasive.errors or evasive.facts:
                evasive_count = len(evasive.facts)
        except LLMError as exc:
            log.info("Evasive-answer check skipped: %s", exc)
    result = ExtractionResult(
        MODULE, inp.document_id, evasive.model if evasive_count is not None else analysis.method,
        EvasiveAnswerExtractor.prompt.version if evasive_count is not None else TONE_METHOD_VERSION,
    )
    result.errors = list(evasive.errors)
    result.facts = list(evasive.facts)
    result.rejected = list(evasive.rejected)
    if analysis.n_sentences:
        quote, page = analysis.strongest or ("", None)
        result.facts.insert(0, ExtractedFactRecord(
            module=MODULE, key="tone_summary", value=analysis.value(inp.period_end, evasive_count),
            period_end=inp.period_end, evidence=Evidence(quote=quote[:1000], page=page), confidence=1.0,
            validated=True, validation_note="computed by code from the transcript text", model=analysis.method[:96],
            prompt_version=TONE_METHOD_VERSION,
        ))
    return result
