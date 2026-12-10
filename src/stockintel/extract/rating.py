"""Credit-rating rationale facts (CRA press release / rationale PDF or HTML).

Fact keys: ``agency``, ``instrument_rating`` (instrument, amount as written, rating, outlook,
action), ``key_driver`` (strength / weakness), ``sensitivity`` (upward / downward), ``liquidity``,
``issuer_not_cooperating``. Amounts stay text; code parses them later.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem


class Agency(EvidenceItem):
    name: str


class InstrumentRating(EvidenceItem):
    instrument: str
    amount_text: str | None = Field(default=None, description="Amount exactly as written, e.g. 'Rs.150 Crore'.")
    rating: str = Field(description="Rating symbol as written, e.g. 'CRISIL A+/Stable' or 'IND A1+'.")
    outlook: str | None = None
    action: str | None = Field(default=None, description="assigned, reaffirmed, upgraded, downgraded, withdrawn, ...")


class Driver(EvidenceItem):
    kind: Literal["strength", "weakness"]
    text: str


class Sensitivity(EvidenceItem):
    direction: Literal["upward", "downward"]
    text: str


class Liquidity(EvidenceItem):
    assessment: str = Field(description="For example Adequate, Strong, Stretched, Poor.")


class NotCooperating(EvidenceItem):
    stated: bool = True


class RatingOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agency: Agency | None = None
    instruments: list[InstrumentRating] = Field(default_factory=list)
    drivers: list[Driver] = Field(default_factory=list)
    sensitivities: list[Sensitivity] = Field(default_factory=list)
    liquidity: Liquidity | None = None
    issuer_not_cooperating: NotCooperating | None = None


RATING_PROMPT = register(
    PromptTemplate(
        name="rating_rationale",
        description="Credit rating rationale: agency, instruments, drivers, sensitivities, liquidity.",
        system=(
            "You read a credit rating rationale (press release) by an Indian rating agency (CRISIL, ICRA, CARE, "
            "India Ratings, Acuite, Infomerics, Brickwork).\n"
            "Return the agency; each rated instrument with amount (as written), rating, outlook and rating action; "
            "the key rating drivers (strengths and weaknesses, one item each, short); the rating sensitivities "
            "(factors for upgrade = upward, for downgrade = downward); the liquidity assessment; and "
            "issuer_not_cooperating only if the text says the issuer did not cooperate.\n\n" + EVIDENCE_RULES
        ),
        user="Rated company: {{ company }}\n{% if title %}Document: {{ title }}\n{% endif %}\n{{ text }}",
    )
)


@register_extractor
class RatingExtractor(Extractor):
    module = "rating"
    doc_types = ("rating_rationale",)
    section_types = ()
    max_whole_doc_pages = 15
    output_schema = RatingOutput
    prompt = RATING_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: RatingOutput = output
        drafts: list[FactDraft] = []
        if out.agency:
            drafts.append(FactDraft("agency", {"name": out.agency.name}, out.agency.evidence))
        for i in out.instruments:
            drafts.append(FactDraft("instrument_rating", i.model_dump(exclude={"evidence"}), i.evidence))
        for d in out.drivers:
            drafts.append(FactDraft("key_driver", {"kind": d.kind, "text": d.text}, d.evidence))
        for s in out.sensitivities:
            drafts.append(FactDraft("sensitivity", {"direction": s.direction, "text": s.text}, s.evidence))
        if out.liquidity:
            drafts.append(FactDraft("liquidity", {"assessment": out.liquidity.assessment}, out.liquidity.evidence))
        if out.issuer_not_cooperating and out.issuer_not_cooperating.stated:
            drafts.append(FactDraft("issuer_not_cooperating", {"stated": True}, out.issuer_not_cooperating.evidence))
        return drafts
