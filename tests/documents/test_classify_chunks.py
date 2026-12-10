from __future__ import annotations

from stockintel.core.contracts import ParsedDocument, ParsedPage, SectionRecord
from stockintel.documents.chunks import leaf_section, make_chunks
from stockintel.documents.classify import classify_document, classify_text
from stockintel.llm.base import LLMResult


def test_rules_classify_common_documents():
    assert classify_text("Moderator: Ladies and gentlemen, welcome to the Q2 FY26 earnings conference call").doc_type == "transcript"
    assert classify_text("Statement of Unaudited Standalone Financial Results for the quarter ended September 30, 2025. Limited Review Report").doc_type == "results"
    assert classify_text("Rating Rationale. Key Rating Drivers. Rating Sensitivity factors. CRISIL A/Stable").doc_type == "rating_rationale"
    c = classify_text("Disclosure under Regulation 30: receipt of order from NHAI", title="Bagging of order")
    assert c.doc_type == "reg30_event" and c.method == "rules"


def test_annual_report_by_content_and_size():
    doc = ParsedDocument(
        pages=[ParsedPage(number=i, text="Annual Report 2025-26. Board's Report. Management Discussion and Analysis") for i in range(1, 101)],
        parser="x",
    )
    c = classify_document(doc)
    assert c.doc_type == "annual_report" and c.confidence > 0.7


class _LLM:
    def structured(self, task, messages, schema, **kw):
        assert task == "classify"
        return schema.model_validate({"doc_type": "presentation", "reason": "slides"})

    def complete(self, *a, **k):  # pragma: no cover
        return LLMResult(text="", model="x")


def test_llm_fallback_only_when_rules_unsure():
    c = classify_text("Q2 highlights", llm=_LLM())
    assert c.doc_type == "presentation" and c.method == "llm"
    sure = classify_text("Moderator: welcome to the earnings conference call transcript", llm=_LLM())
    assert sure.method == "rules"
    assert classify_text("nothing here").doc_type == "other"


def test_chunks_keep_pages_and_section_borders():
    pages = [("Para about gears. " * 25 + "\n\n") * 2 for _ in range(6)]
    sections = [
        SectionRecord(section_type="mdna", page_from=1, page_to=3),
        SectionRecord(section_type="directors_report", page_from=4, page_to=6),
        SectionRecord(section_type="kam_standalone", page_from=6, page_to=6),
    ]
    chunks = make_chunks(pages, sections, target_tokens=400, overlap_tokens=60)
    assert chunks and [c.seq for c in chunks] == list(range(len(chunks)))
    for c in chunks:
        assert c.token_count <= 400 + 200
        leaves = {leaf_section(p, sections) for p in range(c.page_from, c.page_to + 1)}
        assert len(leaves) == 1 and c.section_index in leaves
    assert any(c.page_to > c.page_from for c in chunks)  # chunks may span pages inside a section
    assert leaf_section(6, sections) == 2
