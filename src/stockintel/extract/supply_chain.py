"""Supply-chain facts (module 9): raw materials, imports, source countries, suppliers, commodity exposure.

Reads annual-report MD&A, directors' report (conservation of energy / technology absorption / foreign
exchange annexure: "value of imports calculated on CIF basis") and notes on raw materials consumed,
plus presentations and transcripts.

Fact keys: ``raw_material`` (name, share_text, source_text), ``import_value`` (what, value_text, period_text),
``imported_share`` (share_text, what), ``consumption_split`` (imported_text, indigenous_text),
``source_country`` (country, material), ``supplier`` (name, material, share_text),
``commodity_exposure`` (commodity, text, hedging_text). Amounts stay text; code parses them.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.extract.business_profile import KeywordPagesMixin
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

_KEYWORDS = (r"raw material|import|supplier|vendor|procure|commodit|sourc|cif basis|indigenous|"
             r"price volatility|input cost")


class RawMaterial(EvidenceItem):
    name: str
    share_text: str | None = Field(default=None, description="Share of cost or consumption, as written.")
    source_text: str | None = Field(default=None, description="Where it comes from (domestic / imported / country).")


class ImportValue(EvidenceItem):
    what: str = Field(description="raw materials | components | capital goods | spares | total")
    value_text: str = Field(description="Amount as written, with currency and unit.")
    period_text: str | None = None


class ImportedShare(EvidenceItem):
    what: str = Field(default="raw materials")
    share_text: str = Field(description="Share as written, e.g. '42%'.")


class ConsumptionSplit(EvidenceItem):
    imported_text: str = Field(description="Imported value or percentage, as written.")
    indigenous_text: str = Field(description="Indigenous value or percentage, as written.")
    period_text: str | None = None


class SourceCountry(EvidenceItem):
    country: str
    material: str | None = None


class Supplier(EvidenceItem):
    name: str
    material: str | None = None
    share_text: str | None = None


class CommodityExposure(EvidenceItem):
    commodity: str
    text: str = Field(description="One sentence: how the price affects the company.")
    hedging_text: str | None = Field(default=None, description="Hedging or pass-through, as written.")


class SupplyOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    raw_materials: list[RawMaterial] = Field(default_factory=list)
    import_values: list[ImportValue] = Field(default_factory=list)
    imported_shares: list[ImportedShare] = Field(default_factory=list)
    consumption_splits: list[ConsumptionSplit] = Field(default_factory=list)
    source_countries: list[SourceCountry] = Field(default_factory=list)
    suppliers: list[Supplier] = Field(default_factory=list)
    commodity_exposure: list[CommodityExposure] = Field(default_factory=list)


SUPPLY_PROMPT = register(
    PromptTemplate(
        name="supply_chain",
        description="Raw materials, imports, source countries, suppliers, commodity exposure.",
        system=(
            "You read documents of an Indian listed company for an investment analyst. Find facts about its supply "
            "chain.\nReturn:\n"
            "- raw_materials: key raw materials or inputs, with share of cost and source if written.\n"
            "- import_values: value of imports (for example 'value of imports calculated on CIF basis' for raw "
            "materials, components, capital goods), amount as written.\n"
            "- imported_shares: statements of the imported share of raw materials or inputs.\n"
            "- consumption_splits: tables of imported vs indigenous raw materials consumed (value or %).\n"
            "- source_countries: countries the company buys from.\n"
            "- suppliers: suppliers named in the text (only names that appear in the text).\n"
            "- commodity_exposure: commodities whose price affects the company, and hedging or pass-through.\n\n"
            + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\nDocument: {{ doc_type }} {{ title }}\nSection: {{ section }}\n\n{{ text }}",
    )
)


@register_extractor
class SupplyChainExtractor(KeywordPagesMixin, Extractor):
    module = "supply_chain"
    doc_types = ("annual_report", "presentation", "transcript")
    section_types = ("mdna", "directors_report", "notes")
    page_filters = {"mdna": _KEYWORDS, "directors_report": _KEYWORDS,
                    "notes": r"raw materials? consumed|imported|indigenous|cif basis"}
    keyword_pattern = _KEYWORDS
    max_keyword_pages = 25
    output_schema = SupplyOutput
    prompt = SUPPLY_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: SupplyOutput = output
        groups = [("raw_material", out.raw_materials), ("import_value", out.import_values),
                  ("imported_share", out.imported_shares), ("consumption_split", out.consumption_splits),
                  ("source_country", out.source_countries), ("supplier", out.suppliers),
                  ("commodity_exposure", out.commodity_exposure)]
        return [FactDraft(k, it.model_dump(exclude={"evidence"}, exclude_none=True), it.evidence)
                for k, items in groups for it in items]
