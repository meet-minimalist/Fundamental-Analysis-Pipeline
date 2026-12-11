"""Customer facts (module 10): customers above 10% of revenue (Ind AS 108), top-N share, geography,
exports, government dependence.

Reads the segment note (Ind AS 108 para 34 "information about major customers"), MD&A, presentations
and transcripts.

Fact keys: ``major_customer`` (name, share_text, amount_text, segment), ``no_major_customer`` (text:
the company states that no single customer is 10% or more of revenue), ``top_customers_share``
(n_text, share_text), ``geography_revenue`` (region, amount_text, share_text), ``export_share``
(share_text, amount_text), ``government_share`` (share_text, text), ``named_customer`` (name, text).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.extract.business_profile import KeywordPagesMixin
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

_KEYWORDS = (r"customer|client|10%|ten per ?cent|export|domestic|geograph|outside india|government|PSU|"
             r"public sector|concentration")


class MajorCustomer(EvidenceItem):
    name: str | None = Field(default=None, description="Customer name if written; else null ('Customer A').")
    share_text: str | None = Field(default=None, description="Share of revenue as written.")
    amount_text: str | None = Field(default=None, description="Revenue from this customer as written (amount + unit).")
    segment: str | None = None


class NoMajorCustomer(EvidenceItem):
    text: str = Field(description="The statement that no customer is 10% or more of revenue.")


class TopCustomers(EvidenceItem):
    n_text: str = Field(description="How many customers, e.g. 'top 5', 'top ten'.")
    share_text: str = Field(description="Their share of revenue as written.")


class GeographyRevenue(EvidenceItem):
    region: str = Field(description="India / domestic / outside India / exports / a country or region.")
    amount_text: str | None = None
    share_text: str | None = None


class ExportShare(EvidenceItem):
    share_text: str | None = None
    amount_text: str | None = None


class GovernmentShare(EvidenceItem):
    share_text: str | None = None
    text: str = Field(description="One sentence about dependence on government or PSU customers.")


class NamedCustomer(EvidenceItem):
    name: str
    text: str | None = None


class CustomersOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    major_customers: list[MajorCustomer] = Field(default_factory=list)
    no_major_customer: list[NoMajorCustomer] = Field(default_factory=list)
    top_customers: list[TopCustomers] = Field(default_factory=list)
    geography: list[GeographyRevenue] = Field(default_factory=list)
    exports: list[ExportShare] = Field(default_factory=list)
    government: list[GovernmentShare] = Field(default_factory=list)
    named_customers: list[NamedCustomer] = Field(default_factory=list)


CUSTOMERS_PROMPT = register(
    PromptTemplate(
        name="customers",
        description="Major customers (Ind AS 108), top-N share, geography, exports, government dependence.",
        system=(
            "You read documents of an Indian listed company for an investment analyst. Find facts about its "
            "customers.\nReturn:\n"
            "- major_customers: customers that give 10% or more of revenue (Ind AS 108 'information about major "
            "customers'), with share or revenue amount as written. One item per customer.\n"
            "- no_major_customer: a statement that no single customer gives 10% or more of revenue.\n"
            "- top_customers: share of revenue from the top N customers.\n"
            "- geography: revenue by geography (India / outside India / countries), amount or share as written.\n"
            "- exports: export share or export revenue.\n"
            "- government: dependence on government, PSU or public-sector customers.\n"
            "- named_customers: customers named in the text (maximum 15).\n\n" + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\nDocument: {{ doc_type }} {{ title }}\nSection: {{ section }}\n\n{{ text }}",
    )
)


@register_extractor
class CustomersExtractor(KeywordPagesMixin, Extractor):
    module = "customers"
    doc_types = ("annual_report", "presentation", "transcript")
    section_types = ("note_segment", "mdna", "notes")
    page_filters = {"mdna": r"customer|client|export|government",
                    "notes": r"major customer|single customer|10%|ten per ?cent|outside india|geographical"}
    keyword_pattern = _KEYWORDS
    max_keyword_pages = 25
    output_schema = CustomersOutput
    prompt = CUSTOMERS_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: CustomersOutput = output
        groups = [("major_customer", out.major_customers), ("no_major_customer", out.no_major_customer),
                  ("top_customers_share", out.top_customers), ("geography_revenue", out.geography),
                  ("export_share", out.exports), ("government_share", out.government),
                  ("named_customer", out.named_customers)]
        drafts = []
        for k, items in groups:
            for it in items:
                value = it.model_dump(exclude={"evidence"}, exclude_none=True)
                if window.basis:
                    value["basis"] = window.basis
                drafts.append(FactDraft(k, value, it.evidence))
        return drafts
