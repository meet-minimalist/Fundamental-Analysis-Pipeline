"""Business profile facts (module 1): products, segments, plants, capacities, geography, business model, moat.

Reads annual-report MD&A and directors' report pages, investor presentations and offer documents
(DRHP / RHP business chapter). Numbers stay text (``share_text``, ``capacity_text``); code parses them.

Fact keys: ``product`` (name, segment, description), ``segment`` (name, description),
``plant`` (location, products, capacity_text, status), ``geography`` (region, share_text),
``business_model`` (text), ``moat`` (kind, text), ``market_share_claim`` (market, share_text,
rank_text, period_text) - used by module 14.

This file also holds ``KeywordPagesMixin``: the page selection that the business extractors share
(annual reports by section, other documents by keyword pages).
"""

from __future__ import annotations

import re
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem


class KeywordPagesMixin:
    """Page selection for documents without sections (presentations, transcripts, Reg 30 PDFs).

    * Annual reports with sections: the normal section logic of ``Extractor``.
    * Other documents: pages that match ``keyword_pattern`` (all pages when it is empty), at most
      ``max_keyword_pages`` pages. Long documents are therefore not skipped.
    """

    keyword_pattern: ClassVar[str] = ""
    max_keyword_pages: ClassVar[int] = 40

    def select_ranges(self, inp: ExtractionInput) -> list[tuple[str, str | None, list[int]]]:
        if inp.sections:
            ranges = super().select_ranges(inp)  # type: ignore[misc]
            if ranges:
                return ranges
        n = len(inp.pages)
        if self.keyword_pattern:
            rx = re.compile(self.keyword_pattern, re.I)
            pages = [i + 1 for i, t in enumerate(inp.pages) if t and rx.search(t)]
        else:
            pages = list(range(1, n + 1))
        pages = pages[: self.max_keyword_pages]
        return [("document", None, pages)] if pages else []


class Product(EvidenceItem):
    name: str
    segment: str | None = None
    description: str | None = Field(default=None, description="A few words: what it is and who uses it.")


class Segment(EvidenceItem):
    name: str
    description: str | None = None


class Plant(EvidenceItem):
    location: str
    products: str | None = None
    capacity_text: str | None = Field(default=None, description="Capacity exactly as written, e.g. '1.2 MTPA'.")
    status: Literal["operating", "under_construction", "planned", "unknown"] = "unknown"


class Geography(EvidenceItem):
    region: str = Field(description="Country or region, for example 'India', 'Exports', 'Europe'.")
    share_text: str | None = Field(default=None, description="Share or amount of revenue as written.")


class TextNote(EvidenceItem):
    text: str = Field(description="One sentence in plain words.")


class Moat(EvidenceItem):
    kind: Literal["brand", "cost", "technology", "network", "switching_cost", "licence", "scale", "distribution",
                  "relationships", "other"] = "other"
    text: str


class MarketShareClaim(EvidenceItem):
    market: str = Field(description="The market or product, as written.")
    share_text: str | None = Field(default=None, description="Share as written, e.g. '~35%'.")
    rank_text: str | None = Field(default=None, description="Rank as written, e.g. 'largest', 'No. 2'.")
    period_text: str | None = None


class ProfileOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    products: list[Product] = Field(default_factory=list)
    segments: list[Segment] = Field(default_factory=list)
    plants: list[Plant] = Field(default_factory=list)
    geography: list[Geography] = Field(default_factory=list)
    business_model: list[TextNote] = Field(default_factory=list)
    moats: list[Moat] = Field(default_factory=list)
    market_share_claims: list[MarketShareClaim] = Field(default_factory=list)


PROFILE_PROMPT = register(
    PromptTemplate(
        name="business_profile",
        description="Products, segments, plants, geography, business model, moat, market-share claims.",
        system=(
            "You read documents of an Indian listed company (annual report, investor presentation, offer document) "
            "for an investment analyst. Describe the business only from the text.\n"
            "Return:\n"
            "- products: main products or services (maximum 15).\n"
            "- segments: reportable business segments named in the text.\n"
            "- plants: manufacturing plants, factories, units or project sites with location, capacity as written "
            "and status (operating, under_construction, planned).\n"
            "- geography: revenue by country or region, or domestic vs export, as written.\n"
            "- business_model: how the company earns money (who pays, for what), one sentence per item, maximum 3.\n"
            "- moats: stated competitive advantages (brand, cost, technology, licences, distribution, relationships).\n"
            "- market_share_claims: statements of market share or rank ('largest', 'No. 2', '35% share').\n\n"
            + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\nDocument: {{ doc_type }} {{ title }}\nSection: {{ section }}\n\n{{ text }}",
    )
)


@register_extractor
class BusinessProfileExtractor(KeywordPagesMixin, Extractor):
    module = "business_profile"
    doc_types = ("annual_report", "presentation", "offer_document")
    section_types = ("mdna", "directors_report")
    page_filters = {
        "mdna": r"product|segment|plant|capacit|business|customer|market share|brand|export",
        "directors_report": r"product|segment|plant|capacit|state of (the )?company|business|operations",
    }
    keyword_pattern = (r"product|segment|plant|capacit|business (model|overview)|our business|market share|"
                       r"manufactur|portfolio|geograph|export|leader")
    max_keyword_pages = 30
    output_schema = ProfileOutput
    prompt = PROFILE_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: ProfileOutput = output
        drafts: list[FactDraft] = []
        groups: list[tuple[str, list[EvidenceItem]]] = [
            ("product", out.products), ("segment", out.segments), ("plant", out.plants),
            ("geography", out.geography), ("business_model", out.business_model), ("moat", out.moats),
            ("market_share_claim", out.market_share_claims),
        ]
        for key, items in groups:
            for it in items:
                drafts.append(FactDraft(key, it.model_dump(exclude={"evidence"}, exclude_none=True), it.evidence))
        return drafts
