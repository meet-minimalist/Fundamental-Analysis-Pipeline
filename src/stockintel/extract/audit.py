"""Audit quality facts from the annual report (module 17).

Reads the independent auditor's reports (standalone and consolidated, with KAM and CARO
annexures) and the directors' report pages about the statutory auditor.

Fact keys: ``opinion`` (unmodified / qualified / adverse / disclaimer), ``qualification``,
``emphasis_of_matter``, ``key_audit_matter``, ``caro_adverse_remark``, ``going_concern``,
``other_matter``, ``auditor`` (firm, registration number, partner, tenure text).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

Basis = Literal["standalone", "consolidated", "unknown"]


class AuditOpinion(EvidenceItem):
    basis: Basis = "unknown"
    opinion_type: Literal["unmodified", "qualified", "adverse", "disclaimer"]


class AuditMatter(EvidenceItem):
    basis: Basis = "unknown"
    kind: Literal[
        "qualification", "emphasis_of_matter", "key_audit_matter", "caro_adverse_remark", "going_concern", "other_matter"
    ]
    summary: str = Field(description="One sentence in plain words.")
    caro_clause: str | None = Field(default=None, description="CARO clause number, for example 3(vii)(a).")


class AuditFirm(EvidenceItem):
    firm_name: str
    firm_registration_no: str | None = None
    partner_name: str | None = None
    tenure_text: str | None = Field(default=None, description="Appointment / term as written, e.g. 'for a term of five years'.")


class AuditOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    opinions: list[AuditOpinion] = Field(default_factory=list)
    matters: list[AuditMatter] = Field(default_factory=list)
    auditors: list[AuditFirm] = Field(default_factory=list)


AUDIT_PROMPT = register(
    PromptTemplate(
        name="audit",
        description="Auditor's report: opinion, qualifications, emphasis, KAM, CARO, going concern, firm.",
        system=(
            "You read the independent auditor's report of an Indian listed company (Companies Act 2013, "
            "Standards on Auditing, CARO 2020).\n"
            "Return:\n"
            "- opinions: the audit opinion of each report. 'unmodified' when the auditor says the statements give a "
            "true and fair view without a qualification; 'qualified' for 'except for'; 'adverse'; 'disclaimer' when "
            "the auditor does not express an opinion.\n"
            "- matters: each basis for qualified opinion (qualification), emphasis of matter, key audit matter "
            "(one item per KAM), CARO remark that is adverse (for example undisputed statutory dues not paid, "
            "defaults in repayment, fraud, funds used for other purposes, cash losses), material uncertainty about "
            "going concern (going_concern), other matter. Do not list CARO clauses that say 'not applicable' or "
            "report no problem.\n"
            "- auditors: the audit firm that signs, its firm registration number, the partner, and the appointment "
            "term if the text states it.\n"
            "Set basis to standalone or consolidated from the report title.\n\n" + EVIDENCE_RULES
        ),
        user=(
            "Company: {{ company }}\nSection: {{ section }}{% if basis %} ({{ basis }}){% endif %}\n\n{{ text }}"
        ),
    )
)


@register_extractor
class AuditExtractor(Extractor):
    module = "audit"
    doc_types = ("annual_report",)
    section_types = ("auditor_report", "kam", "caro", "directors_report")
    page_filters = {"directors_report": r"statutory\s+auditors?|auditors?\s+of\s+the\s+company"}
    output_schema = AuditOutput
    prompt = AUDIT_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: AuditOutput = output
        drafts: list[FactDraft] = []

        def basis(b: str) -> str:
            return b if b != "unknown" else (window.basis or "unknown")

        for o in out.opinions:
            drafts.append(FactDraft("opinion", {"basis": basis(o.basis), "opinion_type": o.opinion_type}, o.evidence))
        for mt in out.matters:
            value = {"basis": basis(mt.basis), "summary": mt.summary}
            if mt.caro_clause:
                value["caro_clause"] = mt.caro_clause
            drafts.append(FactDraft(mt.kind, value, mt.evidence))
        for a in out.auditors:
            drafts.append(FactDraft("auditor", a.model_dump(exclude={"evidence"}), a.evidence))
        return drafts
