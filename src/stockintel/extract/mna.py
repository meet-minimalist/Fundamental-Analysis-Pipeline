"""M&A facts (module 8): acquisitions, mergers, demergers, divestments, joint ventures, open offers.

Reads the annual-report directors' report (subsidiaries, schemes of arrangement, material events) and
Reg 30 PDFs about deals. (``extract/reg30.py`` also tags deals in Reg 30 disclosures; this extractor
asks for the deal terms in more detail.)

Fact key = deal type: ``acquisition``, ``merger``, ``demerger``, ``divestment``, ``joint_venture``,
``open_offer``. Value: counterparty, value_text, stake_text, consideration (cash / shares / mixed),
rationale, status, date_text. Amounts and percentages stay text.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.extract.business_profile import KeywordPagesMixin
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

_KEYWORDS = (r"acqui|amalgamat|merger|demerger|scheme of arrangement|divest|slump sale|joint venture|"
             r"wholly[- ]owned subsidiary|stake|open offer|business transfer")


class Deal(EvidenceItem):
    deal_type: Literal["acquisition", "merger", "demerger", "divestment", "joint_venture", "open_offer"]
    counterparty: str | None = Field(default=None, description="Target, buyer, seller or partner, as written.")
    value_text: str | None = Field(default=None, description="Deal value as written (amount + unit).")
    stake_text: str | None = Field(default=None, description="Stake bought or sold, e.g. '51%'.")
    consideration: Literal["cash", "shares", "mixed", "unknown"] = "unknown"
    rationale: str | None = Field(default=None, description="Stated reason, one sentence.")
    status: Literal["announced", "approved", "completed", "terminated", "unknown"] = "unknown"
    date_text: str | None = None


class DealsOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    deals: list[Deal] = Field(default_factory=list)


MNA_PROMPT = register(
    PromptTemplate(
        name="mna",
        description="Acquisitions, mergers, demergers, divestments, joint ventures, open offers.",
        system=(
            "You read documents of an Indian listed company for an investment analyst. List its deals: acquisitions "
            "of companies, businesses or stakes; mergers and amalgamations; demergers; sales of businesses, units or "
            "stakes (divestment); new joint ventures; open offers. For each: counterparty, value, stake, form of "
            "payment, stated rationale, status and date as written.\n"
            "Do not list: investments in mutual funds or bonds, routine incorporation of a new subsidiary without a "
            "purchase, insider trading or SAST disclosures by shareholders.\n\n" + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\nDocument: {{ doc_type }} {{ title }}\nSection: {{ section }}\n\n{{ text }}",
    )
)


@register_extractor
class MnaExtractor(KeywordPagesMixin, Extractor):
    module = "mna"
    doc_types = ("annual_report", "reg30_event", "offer_document")
    section_types = ("directors_report", "mdna")
    page_filters = {"directors_report": _KEYWORDS, "mdna": _KEYWORDS}
    keyword_pattern = _KEYWORDS
    max_keyword_pages = 15
    output_schema = DealsOutput
    prompt = MNA_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: DealsOutput = output
        return [FactDraft(d.deal_type, d.model_dump(exclude={"evidence", "deal_type"}, exclude_none=True), d.evidence)
                for d in out.deals]
