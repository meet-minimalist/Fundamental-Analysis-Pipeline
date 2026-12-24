"""Extractor framework: LLM facts with evidence, validated against the page text.

How to add an extractor (Wave 2 modules use this)::

    from pydantic import BaseModel, Field
    from stockintel.extract.base import Extractor, FactDraft, register_extractor
    from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
    from stockintel.llm.schemas import EvidenceItem

    class Customer(EvidenceItem):            # every output item carries .evidence (quote + page)
        name: str
        share_text: str | None = None        # copy numbers as text; code parses them later

    class CustomersOut(BaseModel):
        customers: list[Customer] = Field(default_factory=list)

    PROMPT = register(PromptTemplate(
        name="customers",
        system="You read Indian annual reports. List customers named in the text.\\n" + EVIDENCE_RULES,
        user="Company: {{ company }}\\nSection: {{ section }}\\n\\n{{ text }}",
    ))

    @register_extractor
    class CustomersExtractor(Extractor):
        module = "customers"
        doc_types = ("annual_report",)
        section_types = ("mdna", "note_segment")      # base section types (see documents.sections)
        page_filters = {"mdna": r"customer|client"}   # optional: only pages that match
        output_schema = CustomersOut
        prompt = PROMPT

        def items(self, output, window, inp):
            return [FactDraft("customer", c.model_dump(exclude={"evidence"}), c.evidence) for c in output.customers]

    result = CustomersExtractor().run(ExtractionInput.from_db(session, document_id))
    persist_facts(session, result, company_id=..., document_id=...)

The framework selects the sections, splits long text to ``limits.max_section_tokens`` (and the
task's ``num_ctx``), renders the prompt (context: ``text``, ``section``, ``company``, ``title``,
``doc_type``, ``period``), calls the gateway with the output schema, validates every quote
(``extract.evidence``), and returns ``ExtractedFactRecord`` items with model + prompt_version.
Numbers stay text: the LLM never calculates.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, ClassVar

from pydantic import BaseModel
from sqlalchemy import delete
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core.config import load_yaml
from stockintel.core.contracts import ExtractedFactRecord, SectionRecord
from stockintel.core.logging import get_logger
from stockintel.documents.sections import section_base, section_basis
from stockintel.extract.evidence import DEFAULT_THRESHOLD, normalize_text, validate_evidence
from stockintel.llm.base import LLM, LLMError
from stockintel.llm.prompts import PromptTemplate, page_marker
from stockintel.llm.schemas import QuotedEvidence
from stockintel.llm.tokens import chars_for_tokens, estimate_tokens

log = get_logger(__name__)

PROMPT_OVERHEAD_TOKENS = 1800  # instructions + JSON schema in the system message


@dataclass
class ExtractionInput:
    pages: list[str]  # index 0 = page 1
    sections: list[SectionRecord] = field(default_factory=list)
    doc_type: str | None = None
    document_id: int | None = None
    company_id: int | None = None
    isin: str | None = None
    company_name: str | None = None
    period_end: date | None = None
    title: str | None = None
    doc_date: date | None = None  # filing / call date: lets the model tell future targets from past results

    @classmethod
    def from_db(cls, session: Session, document_id: int) -> ExtractionInput:
        from stockintel.documents.service import load_document_pages

        doc, parsed, sections = load_document_pages(session, document_id)
        company = session.get(m.Company, doc.company_id) if doc.company_id else None
        return cls(
            pages=[p.text for p in parsed.pages], sections=sections, doc_type=doc.doc_type, document_id=doc.id,
            company_id=doc.company_id, isin=company.isin if company else None,
            company_name=company.name if company else None, period_end=doc.period_end, title=doc.title,
            doc_date=doc.published_at.date() if getattr(doc, "published_at", None) else None,
        )


@dataclass
class TextWindow:
    label: str  # section type(s), or "document"
    pages: list[int]
    text: str  # page texts with "=== Page N ===" markers
    basis: str | None = None


@dataclass
class FactDraft:
    key: str
    value: dict[str, Any]
    evidence: QuotedEvidence
    period_end: date | None = None
    confidence: float | None = None


@dataclass
class ExtractionResult:
    module: str
    document_id: int | None
    model: str
    prompt_version: str
    facts: list[ExtractedFactRecord] = field(default_factory=list)  # evidence validated
    rejected: list[ExtractedFactRecord] = field(default_factory=list)  # evidence not found
    windows: int = 0
    errors: list[str] = field(default_factory=list)
    seconds: float = 0.0


class Extractor:
    """Base class. Subclasses set the class attributes and implement ``items``."""

    module: ClassVar[str]
    doc_types: ClassVar[tuple[str, ...]] = ()
    section_types: ClassVar[tuple[str, ...]] = ()  # base types; empty = the whole document
    page_filters: ClassVar[dict[str, str]] = {}  # base type -> regex: keep only matching pages
    output_schema: ClassVar[type[BaseModel]]
    prompt: ClassVar[PromptTemplate]
    task: ClassVar[str] = "extract"
    max_whole_doc_pages: ClassVar[int] = 40
    evidence_threshold: ClassVar[float] = DEFAULT_THRESHOLD
    trusted_reader: bool = False  # set by run() from the LLM: skip filters that only guard small models

    # ------------------------------------------------------------------ hooks

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        """Turn one validated LLM output into fact drafts."""
        raise NotImplementedError

    def prompt_context(self, window: TextWindow, inp: ExtractionInput) -> dict[str, Any]:
        return {
            "text": window.text,
            "section": window.label,
            "basis": window.basis or "",
            "company": inp.company_name or inp.isin or "the company",
            "title": inp.title or "",
            "doc_type": inp.doc_type or "",
            "period": inp.period_end.isoformat() if inp.period_end else "",
            "doc_date": inp.doc_date.isoformat() if inp.doc_date else "",
        }

    # ------------------------------------------------------------------ windows

    def select_ranges(self, inp: ExtractionInput) -> list[tuple[str, str | None, list[int]]]:
        """(label, basis, pages) groups to read."""
        n = len(inp.pages)
        if not self.section_types:
            return [("document", None, list(range(1, min(n, self.max_whole_doc_pages) + 1)))]
        wanted = set(self.section_types)
        groups: dict[str | None, tuple[set[str], set[int]]] = {}
        for s in inp.sections:
            base = section_base(s.section_type)
            if base not in wanted:
                continue
            pages = set(range(max(1, s.page_from), min(n, s.page_to) + 1))
            pat = self.page_filters.get(base)
            if pat:
                rx = re.compile(pat, re.I)
                pages = {p for p in pages if rx.search(inp.pages[p - 1] or "")}
            if not pages:
                continue
            key = section_basis(s.section_type)
            labels, pset = groups.setdefault(key, (set(), set()))
            labels.add(s.section_type)
            pset |= pages
        if not groups and not inp.sections and n <= self.max_whole_doc_pages:
            return [("document", None, list(range(1, n + 1)))]
        return [(", ".join(sorted(labels)), basis, sorted(pset)) for basis, (labels, pset) in groups.items()]

    def windows(self, inp: ExtractionInput, max_tokens: int) -> list[TextWindow]:
        out: list[TextWindow] = []
        for label, basis, pages in self.select_ranges(inp):
            buf: list[str] = []
            buf_pages: list[int] = []
            used = 0
            for p in pages:
                text = (inp.pages[p - 1] or "").strip()
                if not text:
                    continue
                pieces = _split_long(text, max_tokens - 50)
                for piece in pieces:
                    block = f"{page_marker(p)}\n{piece}"
                    t = estimate_tokens(block)
                    if buf and used + t > max_tokens:
                        out.append(TextWindow(label, buf_pages, "\n\n".join(buf), basis))
                        buf, buf_pages, used = [], [], 0
                    buf.append(block)
                    if p not in buf_pages:
                        buf_pages.append(p)
                    used += t
            if buf:
                out.append(TextWindow(label, buf_pages, "\n\n".join(buf), basis))
        return out

    # ------------------------------------------------------------------ run

    def token_budget(self, llm: LLM) -> int:
        fixed = getattr(llm, "window_tokens", None)  # handoff backend: fixed window size
        if isinstance(fixed, int) and fixed > 0:
            return fixed
        cfg = load_yaml("llm")
        limit = int((cfg.get("limits") or {}).get("max_section_tokens", 12000))
        try:
            tc = llm.task_config(self.task)  # type: ignore[attr-defined]
            num_ctx, max_out = tc.num_ctx, tc.max_output_tokens
        except (AttributeError, LLMError):
            task = (cfg.get("tasks") or {}).get(self.task, {})
            num_ctx, max_out = int(task.get("num_ctx", 16384)), int(task.get("max_output_tokens", 4096))
        return max(1000, min(limit, num_ctx - max_out - PROMPT_OVERHEAD_TOKENS))

    def run(self, inp: ExtractionInput, llm: LLM | None = None) -> ExtractionResult:
        import time

        if llm is None:
            from stockintel.llm.gateway import get_llm

            llm = get_llm()
        started = time.monotonic()
        self.trusted_reader = getattr(llm, "trusted_reader", False) is True
        model = llm.model_for(self.task)
        result = ExtractionResult(self.module, inp.document_id, model, self.prompt.version)
        seen: set[tuple[str, str, str]] = set()
        for window in self.windows(inp, self.token_budget(llm)):
            result.windows += 1
            messages = self.prompt.render(**self.prompt_context(window, inp))
            try:
                output = llm.structured(self.task, messages, self.output_schema)
            except LLMError as exc:
                result.errors.append(f"{window.label} pages {window.pages[0]}-{window.pages[-1]}: {exc}")
                log.warning("%s: LLM failed on %s: %s", self.module, window.label, exc)
                continue
            for draft in self.items(output, window, inp):
                # one sentence can prove two facts (capex FY27 and FY28): the value is part of the identity
                dedupe = (draft.key, normalize_text(draft.evidence.quote),
                          json.dumps(draft.value, sort_keys=True, default=str))
                if dedupe in seen:
                    continue
                seen.add(dedupe)
                fact = self._validate(draft, inp, model)
                (result.facts if fact.validated else result.rejected).append(fact)
        result.seconds = round(time.monotonic() - started, 3)
        return result

    def _validate(self, draft: FactDraft, inp: ExtractionInput, model: str) -> ExtractedFactRecord:
        check = validate_evidence(
            draft.evidence.quote, draft.evidence.page, inp.pages, threshold=self.evidence_threshold
        )
        conf = round(check.score / 100.0, 3) if check.ok else 0.0
        if draft.confidence is not None and check.ok:
            conf = round(conf * draft.confidence, 3)
        return ExtractedFactRecord(
            module=self.module,
            key=draft.key,
            value=draft.value,
            period_end=draft.period_end or inp.period_end,
            evidence=draft.evidence.to_contract(check.corrected_page if check.ok else draft.evidence.page),
            confidence=conf,
            validated=check.ok,
            validation_note=f"{check.note} (score {check.score:.0f})"[:500],
            model=model,
            prompt_version=self.prompt.version,
        )


def _split_long(text: str, max_tokens: int) -> list[str]:
    if estimate_tokens(text) <= max_tokens:
        return [text]
    size = chars_for_tokens(max_tokens)
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            cut = text.rfind("\n", start + size // 2, end)
            end = cut if cut > start else end
        out.append(text[start:end])
        start = end
    return out


# --------------------------------------------------------------------------- registry + persistence

EXTRACTORS: dict[str, type[Extractor]] = {}


def register_extractor(cls: type[Extractor]) -> type[Extractor]:
    EXTRACTORS[cls.module] = cls
    return cls


def get_extractor(module: str) -> Extractor:
    _load_builtin()
    try:
        return EXTRACTORS[module]()
    except KeyError as exc:
        raise KeyError(f"Unknown extractor '{module}'. Known: {', '.join(sorted(EXTRACTORS))}") from exc


BUILTIN_EXTRACTORS = (
    "audit", "rating", "reg30",
    "business_profile", "supply_chain", "customers", "order_book", "capex", "mna",
    "guidance", "management_tone", "director_profiles", "remuneration",
)


def _load_builtin() -> None:
    import importlib

    for name in BUILTIN_EXTRACTORS:
        try:
            importlib.import_module(f"stockintel.extract.{name}")
        except ModuleNotFoundError as exc:
            if exc.name != f"stockintel.extract.{name}":
                raise


def persist_facts(
    session: Session,
    result: ExtractionResult,
    *,
    company_id: int,
    document_id: int,
    include_rejected: bool = False,
    replace: bool = True,
) -> int:
    """Write facts to ``extracted_fact``. ``replace`` first deletes this module's facts of the document."""
    if replace:
        session.execute(
            delete(m.ExtractedFact).where(
                m.ExtractedFact.document_id == document_id, m.ExtractedFact.module == result.module
            )
        )
    facts: Sequence[ExtractedFactRecord] = result.facts + (result.rejected if include_rejected else [])
    for f in facts:
        session.add(
            m.ExtractedFact(
                company_id=company_id, document_id=document_id, module=f.module, key=f.key[:96], value=f.value,
                period_end=f.period_end, quote=f.evidence.quote, page=f.evidence.page, confidence=f.confidence,
                validated=f.validated, validation_note=f.validation_note, model=f.model[:96],
                prompt_version=f.prompt_version[:32],
            )
        )
    session.flush()
    return len(facts)
