"""Small output schemas shared by LLM tasks.

``QuotedEvidence`` is the evidence object that every LLM output item carries. It differs from
``contracts.Evidence`` only in that ``page`` is required (the model must cite a page).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from stockintel.core.contracts import Evidence


class QuotedEvidence(BaseModel):
    model_config = ConfigDict(extra="ignore")

    quote: str = Field(description="Exact words copied from the document text (10-60 words).")
    page: int = Field(description="Number N of the nearest '=== Page N ===' line above the quote.")

    def to_contract(self, page: int | None = None) -> Evidence:
        return Evidence(quote=self.quote.strip(), page=page if page is not None else self.page)


class EvidenceItem(BaseModel):
    """Base class for LLM output items: each item has its own evidence."""

    model_config = ConfigDict(extra="ignore")

    evidence: QuotedEvidence


class GenericFact(EvidenceItem):
    key: str = Field(description="Short snake_case name of the fact, for example auditor_name.")
    value: str = Field(description="The fact in a few words, as written in the document.")


class GenericFacts(BaseModel):
    model_config = ConfigDict(extra="ignore")

    facts: list[GenericFact] = Field(default_factory=list)


class DocTypeChoice(BaseModel):
    model_config = ConfigDict(extra="ignore")

    doc_type: str
    reason: str = ""
