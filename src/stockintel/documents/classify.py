"""Document type from content, when the announcement category does not say it.

Rules look at the title and the first pages (weighted phrase hits per ``DocType``). When the
rules are not sure (low score or a small margin) and an LLM is given, the LLM chooses from the
same list (task ``classify``). The LLM never overrides a confident rule result.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from stockintel.core.contracts import DocType, ParsedDocument
from stockintel.core.logging import get_logger
from stockintel.llm.base import LLM, LLMError

log = get_logger(__name__)

# (pattern, weight) per type; patterns run on lower-case text of the title + first pages
RULES: dict[str, list[tuple[str, float]]] = {
    DocType.ANNUAL_REPORT: [
        (r"annual report", 2.0), (r"board'?s'? report|directors'? report", 2.0),
        (r"management discussion (and|&) analysis", 1.5), (r"report on corporate governance|corporate governance report", 1.5),
        (r"business responsibility (and|&) sustainability report", 1.5), (r"independent auditor'?s'? report", 1.0),
    ],
    DocType.RESULTS: [
        (r"(audited|unaudited|un-audited) (standalone |consolidated )?financial results", 3.0),
        (r"statement of (standalone |consolidated )?(audited|unaudited|un-audited) (financial )?results", 3.0),
        (r"quarter ended", 1.0), (r"limited review report", 2.0), (r"regulation 33", 1.5),
    ],
    DocType.TRANSCRIPT: [
        (r"earnings (conference )?call", 2.5), (r"conference call", 1.5), (r"\bmoderator\s*:", 3.0),
        (r"ladies and gentlemen", 1.5), (r"transcript", 2.0), (r"question[- ]and[- ]answer session", 2.0),
    ],
    DocType.PRESENTATION: [
        (r"investor presentation|earnings presentation|investor deck", 3.0), (r"safe harbou?r", 1.5),
        (r"key highlights", 0.5), (r"thank you", 0.3),
    ],
    DocType.RATING_RATIONALE: [
        (r"rating rationale|press release", 2.0), (r"rated instruments?|instrument details", 2.0),
        (r"\b(crisil|icra|care ratings|careedge|india ratings|acuit[eé]|infomerics|brickwork)\b", 1.5),
        (r"rating sensitivity|rating sensitivities|key rating drivers?", 3.0), (r"outlook\s*:?\s*(stable|positive|negative)", 1.0),
    ],
    DocType.AGM_NOTICE: [
        (r"notice is hereby given that the .{0,30}annual general meeting", 4.0), (r"e-voting", 0.8),
        (r"notice of (the )?.{0,20}annual general meeting", 2.0),
    ],
    DocType.BOARD_MEETING: [
        (r"outcome of (the )?board meeting", 3.0), (r"intimation of (the )?board meeting", 3.0),
        (r"meeting of the board of directors (of the company )?(is|was|will be) (scheduled|held)", 2.0),
    ],
    DocType.REG30_EVENT: [
        (r"regulation 30", 2.0), (r"disclosure under regulation 30", 1.0), (r"(receipt|award|bagging) of (an? )?(order|contract)", 2.5),
        (r"acquisition|amalgamation|scheme of arrangement|merger", 1.0), (r"resignation|appointment|cessation", 1.0),
        (r"key managerial personnel|statutory auditor", 0.8),
    ],
    DocType.RPT_DISCLOSURE: [(r"related party transactions? (for|disclosure)", 2.0), (r"regulation 23\(9\)", 3.0)],
    DocType.OFFER_DOCUMENT: [
        (r"draft red herring prospectus|red herring prospectus|\bprospectus\b", 3.0), (r"book running lead managers?", 2.0),
        (r"\bthe offer\b|issue opens", 1.0),
    ],
    DocType.REGULATORY_ORDER: [
        (r"securities and exchange board of india", 1.0), (r"\border\b", 0.5), (r"adjudicating officer|whole time member", 3.0),
        (r"under section 11(b)?|section 15[a-z]", 2.0), (r"noticee", 2.5),
    ],
    DocType.BROKER_REPORT: [(r"target price|\btp\b", 2.0), (r"\b(buy|sell|accumulate|reduce|hold)\b", 0.5), (r"analyst certification|research analyst", 2.0)],
}

RULE_MIN_SCORE = 3.0
RULE_MIN_MARGIN = 1.5


@dataclass(frozen=True)
class Classification:
    doc_type: str
    confidence: float
    method: str  # rules | llm | default
    reason: str
    scores: dict[str, float]


def rule_scores(text: str) -> dict[str, float]:
    low = text.lower()
    scores: dict[str, float] = {}
    for doc_type, rules in RULES.items():
        total = 0.0
        for pat, weight in rules:
            hits = len(re.findall(pat, low))
            total += weight * min(hits, 3) ** 0.5 if hits else 0.0
        if total:
            scores[str(doc_type)] = round(total, 2)
    return scores


def classify_text(
    text: str,
    *,
    title: str | None = None,
    page_count: int | None = None,
    llm: LLM | None = None,
) -> Classification:
    """Classify from title + first-pages text."""
    blob = f"{title or ''}\n{text}"
    scores = rule_scores(blob)
    if page_count and page_count >= 80:
        scores[DocType.ANNUAL_REPORT] = scores.get(DocType.ANNUAL_REPORT, 0) + 2.0
        if DocType.OFFER_DOCUMENT in scores:
            scores[DocType.OFFER_DOCUMENT] += 1.0
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if ranked:
        top, top_score = ranked[0]
        margin = top_score - (ranked[1][1] if len(ranked) > 1 else 0.0)
        if top_score >= RULE_MIN_SCORE and margin >= RULE_MIN_MARGIN:
            conf = min(0.95, 0.55 + 0.05 * top_score + 0.05 * margin)
            return Classification(top, round(conf, 2), "rules", f"score {top_score}, margin {margin:.1f}", scores)
    if llm is not None:
        try:
            from stockintel.llm.prompts import CLASSIFY_DOCUMENT
            from stockintel.llm.schemas import DocTypeChoice

            choices = [str(d) for d in DocType]
            messages = CLASSIFY_DOCUMENT.render(doc_types=choices, title=title or "", text=text[:6000])
            out = llm.structured("classify", messages, DocTypeChoice)
            if out.doc_type in choices:
                return Classification(out.doc_type, 0.6, "llm", out.reason[:200], scores)
        except LLMError as exc:
            log.info("LLM classification not possible: %s", exc)
    if ranked:
        top, top_score = ranked[0]
        return Classification(top, round(min(0.5, 0.2 + 0.05 * top_score), 2), "rules", "weak rule match", scores)
    return Classification(DocType.OTHER, 0.1, "default", "no rule matched", scores)


def classify_document(
    parsed: ParsedDocument, *, title: str | None = None, llm: LLM | None = None, first_pages: int = 4
) -> Classification:
    text = "\n".join(p.text for p in parsed.pages[:first_pages])[:20000]
    return classify_text(text, title=title, page_count=len(parsed.pages), llm=llm)
