"""Remuneration of directors and KMP from the annual report (module 6, "pay vs profit").

Pages: the directors' report annexure with the Rule 5 (Companies (Appointment and
Remuneration of Managerial Personnel) Rules) disclosure, the corporate governance report
(remuneration of directors) and the MGT-9 / extract tables.

The LLM copies amounts as text with the unit of the table ("Rs. in lakhs"); code converts them
(``parse_amount_inr``). Fact key ``kmp_remuneration`` (module ``remuneration``), value:
``name``, ``designation``, ``amount_text``, ``unit_text``, ``amount_inr`` (code), ``ratio_to_median``
(code), ``increase_pct`` (code), ``is_promoter``.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from stockintel.documents.sections import section_base
from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

MODULE = "remuneration"


class PayItem(EvidenceItem):
    name: str
    designation: str | None = None
    amount_text: str | None = Field(default=None, description="Total remuneration for the year, as written.")
    unit_text: str | None = Field(default=None, description="Unit of the amount as written, e.g. 'Rs. in Lakhs'.")
    ratio_to_median_text: str | None = Field(default=None, description="Ratio to median employee pay, as written.")
    increase_text: str | None = Field(default=None, description="Percentage increase in the year, as written.")
    is_promoter: bool | None = None


class PayOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[PayItem] = Field(default_factory=list)


PAY_PROMPT = register(
    PromptTemplate(
        name="kmp_remuneration",
        description="Remuneration of directors and KMP (amount, unit, ratio to median, increase).",
        system=(
            "You read the remuneration disclosures in the annual report of an Indian listed company (Rule 5 of the "
            "Managerial Remuneration Rules, the corporate governance report, remuneration tables).\n"
            "For each executive director and key managerial person (MD, whole-time director, CEO, CFO, company "
            "secretary) return: name, designation, the TOTAL remuneration for the year as written, the unit of the "
            "table as written (for example 'Rs. in Lakhs' or '₹ in crore'), the ratio to the median remuneration of "
            "employees as written, the percentage increase as written, and is_promoter when the text says the person "
            "is a promoter.\nSitting fees of independent directors are not needed.\n\n" + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\nSection: {{ section }}\n\n{{ text }}",
    )
)


MAX_PAY_PAGES = 12
_ACCOUNTS = {"auditor_report", "kam", "caro", "ifc_report", "balance_sheet", "profit_loss", "changes_in_equity",
             "cash_flow", "notes"}
_PAY_SUBJECT = re.compile(
    r"median\s+remuneration|remuneration\s+(?:paid|drawn)|197\s*\(\s*12\s*\)|rule\s+5\s*\(|sitting\s+fees"
    r"|remuneration\s+(?:to|of)\s+(?:the\s+)?(?:executive|non[\s-]*executive|whole|managing|directors?|key\s+managerial|independent)",
    re.I,
)
_AMOUNT = re.compile(r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+\.\d{1,2}\b")


@register_extractor
class RemunerationExtractor(Extractor):
    module = MODULE
    doc_types = ("annual_report",)
    output_schema = PayOutput
    prompt = PAY_PROMPT

    def select_ranges(self, inp: ExtractionInput) -> list[tuple[str, str | None, list[int]]]:
        """Pages with pay subjects and amounts, in every part except the accounts.

        The pay tables are often in an annexure (Section 197(12), Rule 5) that is not in the directors' report
        section, so the sections are used only to leave out the auditor's reports, statements and notes."""
        skip = {
            p for s in inp.sections if section_base(s.section_type) in _ACCOUNTS
            for p in range(s.page_from, s.page_to + 1)
        }
        pages = [
            n for n, t in enumerate(inp.pages, 1)
            if n not in skip and t and _PAY_SUBJECT.search(t) and len(_AMOUNT.findall(t)) >= 4
        ]
        return [("pay pages", None, pages[:MAX_PAY_PAGES])] if pages else []

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: PayOutput = output
        drafts = []
        for it in out.items:
            raw = it.model_dump(exclude={"evidence"})
            value = {k: v for k, v in raw.items() if v not in (None, "")}
            amount = parse_amount_inr(it.amount_text, it.unit_text)
            if amount is not None and _number_in(it.amount_text, it.evidence.quote):
                value["amount_inr"] = amount
            ratio = parse_ratio(it.ratio_to_median_text)
            if ratio is not None:
                value["ratio_to_median"] = ratio
            inc = parse_change(it.increase_text)
            if inc is not None:
                value["increase_pct"] = inc
            drafts.append(FactDraft("kmp_remuneration", value, it.evidence))
        return drafts


_UNIT = (
    (re.compile(r"\bcr(ore)?s?\b", re.I), 1e7),
    (re.compile(r"\blakhs?\b|\blacs?\b", re.I), 1e5),
    (re.compile(r"\bmillions?\b|\bmn\b", re.I), 1e6),
    (re.compile(r"\bthousands?\b|(?<![\d,.])'?000'?s?\b", re.I), 1e3),  # not the end of "1,96,92,000"
)
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def parse_number(text: str | None) -> float | None:
    mt = _NUM.search(text or "")
    return float(mt.group(0).replace(",", "")) if mt else None


def parse_change(text: str | None) -> float | None:
    """Change in percent. Brackets or a minus sign mean a decrease: "(6.26)" and "-76%" are negative."""
    n = parse_number(text)
    if n is None:
        return None
    return -n if re.search(r"\(\s*\d[\d,.]*\s*%?\s*\)|(?:^|[^\w%.)])[-\u2212\u2013]\s*\d", text or "") else n


def parse_ratio(text: str | None) -> float | None:
    """Pay as a multiple of the median: "94:1" and "1:94" are both 94."""
    mt = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*:\s*(\d[\d,]*(?:\.\d+)?)", text or "")
    if mt:
        a, b = (float(x.replace(",", "")) for x in mt.groups())
        if a == 1 and b > 0:
            return b
    return parse_number(text)


def parse_amount_inr(amount_text: str | None, unit_text: str | None = None) -> float | None:
    """Amount in rupees: '125.40' with 'Rs. in Lakhs' -> 12,540,000. The unit may also be in the amount."""
    n = parse_number(amount_text)
    if n is None:
        return None
    for rx, factor in _UNIT:
        if rx.search(amount_text or "") or rx.search(unit_text or ""):
            return n * factor
    return n


def _number_in(amount_text: str | None, quote: str) -> bool:
    mt = _NUM.search(amount_text or "")
    return bool(mt) and mt.group(0).replace(",", "") in quote.replace(",", "")
