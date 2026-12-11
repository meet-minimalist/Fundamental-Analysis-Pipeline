"""LLM extractor for broker / industry reports: rating, target price, key thesis (evidence rule).

The LLM copies text (rating word, target price as written, thesis sentences with quotes); code
parses the target-price number. Facts whose quote is not found on the page are rejected.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

RatingWord = Literal["buy", "accumulate", "add", "outperform", "hold", "neutral", "reduce", "underperform", "sell",
                     "not_rated"]


class ReportRating(EvidenceItem):
    rating: RatingWord
    target_price_text: str | None = Field(default=None, description="Target price exactly as written, e.g. 'Rs 1,250'.")
    report_date_text: str | None = Field(default=None, description="Report date as written.")


class ThesisPoint(EvidenceItem):
    point: str = Field(description="One key argument of the report in plain words (max 25 words).")
    stance: Literal["positive", "negative", "neutral"] = "neutral"


class ThirdPartyOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ratings: list[ReportRating] = Field(default_factory=list)
    thesis: list[ThesisPoint] = Field(default_factory=list)


THIRD_PARTY_PROMPT = register(PromptTemplate(
    name="third_party_report",
    description="Broker / industry report: rating, target price, key thesis.",
    system=(
        "You read a research report about an Indian listed company or industry, written by a broker or a "
        "research firm. Return:\n"
        "- ratings: the report's rating for {{ company }} (buy / accumulate / add / outperform / hold / neutral / "
        "reduce / underperform / sell; not_rated when there is none), the target price exactly as written, and the "
        "report date as written. Only for {{ company }}, not for other companies in the report.\n"
        "- thesis: up to 5 key arguments of the report (growth drivers, risks, valuation view).\n\n" + EVIDENCE_RULES
    ),
    user="Company: {{ company }}\nDocument: {{ title }}\n\n{{ text }}",
))

_PRICE_RX = re.compile(r"(?:rs\.?|inr|₹)?\s*([0-9][0-9,]*(?:\.[0-9]+)?)", re.I)


def parse_price(text: str | None) -> Decimal | None:
    """'Rs 1,250' -> Decimal('1250'). Returns None when no number is found."""
    if not text:
        return None
    m = _PRICE_RX.search(text)
    if not m:
        return None
    try:
        v = Decimal(m.group(1).replace(",", ""))
    except InvalidOperation:
        return None
    return v if v > 0 else None


@register_extractor
class ThirdPartyExtractor(Extractor):
    module = "third_party"
    doc_types = ("broker_report", "industry_report")
    section_types = ()  # whole document (first pages)
    max_whole_doc_pages = 12
    output_schema = ThirdPartyOut
    prompt = THIRD_PARTY_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: ThirdPartyOut = output
        drafts = []
        for r in out.ratings:
            drafts.append(FactDraft("rating", {"rating": r.rating, "target_price_text": r.target_price_text,
                                               "report_date_text": r.report_date_text}, r.evidence))
        for t in out.thesis[:5]:
            drafts.append(FactDraft("thesis", {"point": t.point, "stance": t.stance}, t.evidence))
        return drafts


def summarize_facts(facts: list[Any]) -> dict[str, Any]:
    """Rating, target price (parsed by code) and a short summary from validated facts."""
    rating = target = None
    points = []
    for f in facts:
        if not f.validated:
            continue
        if f.key == "rating" and rating is None:
            rating = (f.value or {}).get("rating")
            target = parse_price((f.value or {}).get("target_price_text"))
        elif f.key == "thesis":
            points.append(f"{(f.value or {}).get('stance', 'neutral')}: {(f.value or {}).get('point', '')}")
    summary = "; ".join(p for p in points[:4] if p.strip()) or None
    return {"rating": rating if rating != "not_rated" else None, "target_price": target,
            "summary": summary[:1000] if summary else None}
