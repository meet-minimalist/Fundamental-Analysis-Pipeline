"""Regulation 30 event facts (order wins, M&A, KMP / auditor / director changes, ...).

Fact key = the event type. Values keep amounts and dates as written (text); stated reasons for
resignations are copied verbatim.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

EventType = Literal[
    "order_win", "acquisition", "merger_amalgamation", "divestment", "joint_venture", "kmp_change",
    "auditor_change", "director_change", "credit_rating", "fund_raising", "litigation", "other",
]


class Reg30Event(EvidenceItem):
    event_type: EventType
    summary: str = Field(description="One sentence in plain words.")
    counterparty: str | None = Field(default=None, description="Customer, target company, buyer or seller.")
    value_text: str | None = Field(default=None, description="Order / deal value exactly as written.")
    date_text: str | None = Field(default=None, description="Effective or execution date as written.")
    execution_period: str | None = None
    person_name: str | None = None
    role: str | None = Field(default=None, description="For example CFO, Company Secretary, Statutory Auditor, Independent Director.")
    change: Literal["appointment", "resignation", "cessation", "re-appointment", "other"] | None = None
    stated_reason: str | None = Field(default=None, description="Reason as written in the letter, verbatim.")


class Reg30Output(BaseModel):
    model_config = ConfigDict(extra="ignore")

    events: list[Reg30Event] = Field(default_factory=list)


REG30_PROMPT = register(
    PromptTemplate(
        name="reg30_event",
        description="Regulation 30 disclosure: event type and key fields.",
        system=(
            "You read a disclosure by an Indian listed company under Regulation 30 of the SEBI Listing Regulations.\n"
            "Return each material event in the text: order or contract wins (customer, value, execution period), "
            "acquisitions, mergers / amalgamations, divestments, joint ventures, changes of key managerial personnel "
            "(CEO, CFO, company secretary), auditor changes, director changes, credit ratings, fund raising, "
            "litigation. For a resignation copy the reason stated by the person. Use 'other' only if no type fits. "
            "Do not list routine statements (for example 'this is for your information').\n\n" + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\n{% if title %}Subject: {{ title }}\n{% endif %}\n{{ text }}",
    )
)


@register_extractor
class Reg30Extractor(Extractor):
    module = "reg30"
    doc_types = ("reg30_event", "board_meeting")
    section_types = ()
    max_whole_doc_pages = 12
    output_schema = Reg30Output
    prompt = REG30_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: Reg30Output = output
        return [
            FactDraft(e.event_type, e.model_dump(exclude={"evidence"}, exclude_none=True), e.evidence)
            for e in out.events
        ]
