"""Capital-allocation facts (module 13): R&D spend, capex plans, commissioning, capacity additions.

Cash-flow numbers (capex, dividends, buybacks, debt repayment) come from XBRL in
``analytics/capital_allocation.py``. This extractor reads what XBRL does not have: R&D expenditure
(directors' report annexure "Research and Development" and the note on other expenses), announced capex plans with amount,
purpose and timeline, and statements that a plant or line was commissioned.

Fact keys: ``rnd_expense`` (value_text, period_text, kind: revenue / capital / total, share_text),
``capex_plan`` (value_text, purpose, timeline_text, capacity_text), ``commissioning`` (asset, date_text,
capacity_text), ``capex_funding`` (text).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.extract.business_profile import KeywordPagesMixin
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

_KEYWORDS = (r"research and development|r\s?&\s?d\b|capex|capital expenditure|expansion|commission|"
             r"greenfield|brownfield|new (plant|facility|line)|capacity (addition|expansion)|debottleneck")


class RnD(EvidenceItem):
    value_text: str = Field(description="Amount as written, with unit.")
    kind: Literal["revenue", "capital", "total", "unknown"] = "unknown"
    period_text: str | None = None
    share_text: str | None = Field(default=None, description="R&D as % of revenue, if written.")


class CapexPlan(EvidenceItem):
    value_text: str | None = Field(default=None, description="Planned amount as written.")
    purpose: str = Field(description="What the money is for, in a few words.")
    timeline_text: str | None = Field(default=None, description="When, as written (e.g. 'by Q4 FY27').")
    capacity_text: str | None = None


class Commissioning(EvidenceItem):
    asset: str = Field(description="Plant, line or project that started.")
    date_text: str | None = None
    capacity_text: str | None = None


class Funding(EvidenceItem):
    text: str = Field(description="How capex is funded (internal accruals, debt, equity), one sentence.")


class CapexOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    rnd: list[RnD] = Field(default_factory=list)
    capex_plans: list[CapexPlan] = Field(default_factory=list)
    commissioned: list[Commissioning] = Field(default_factory=list)
    funding: list[Funding] = Field(default_factory=list)


CAPEX_PROMPT = register(
    PromptTemplate(
        name="capex",
        description="R&D expenditure, capex plans, commissioning, funding.",
        system=(
            "You read documents of an Indian listed company for an investment analyst. Find facts about how it "
            "invests.\nReturn:\n"
            "- rnd: expenditure on research and development (revenue, capital or total) with the amount as "
            "written, and R&D as % of revenue if written.\n"
            "- capex_plans: announced or planned capital expenditure: amount, purpose, timeline, capacity.\n"
            "- commissioned: plants, lines or projects that were commissioned or started commercial production.\n"
            "- funding: how the capex is funded.\n"
            "Do not return capex amounts of past years from the cash flow statement.\n\n" + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\nDocument: {{ doc_type }} {{ title }}\nSection: {{ section }}\n\n{{ text }}",
    )
)


@register_extractor
class CapexExtractor(KeywordPagesMixin, Extractor):
    module = "capex"
    doc_types = ("annual_report", "presentation", "transcript")
    section_types = ("directors_report", "mdna", "notes")
    page_filters = {"directors_report": _KEYWORDS, "mdna": _KEYWORDS,
                    "notes": r"research and development expenditure|r\s?&\s?d expenditure"}
    keyword_pattern = _KEYWORDS
    max_keyword_pages = 20
    output_schema = CapexOutput
    prompt = CAPEX_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: CapexOutput = output
        groups = [("rnd_expense", out.rnd), ("capex_plan", out.capex_plans), ("commissioning", out.commissioned),
                  ("capex_funding", out.funding)]
        return [FactDraft(k, it.model_dump(exclude={"evidence"}, exclude_none=True), it.evidence)
                for k, items in groups for it in items]
