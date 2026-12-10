from __future__ import annotations

import pytest

from stockintel.core.contracts import SectionRecord
from stockintel.extract.audit import AUDIT_PROMPT, AuditExtractor
from stockintel.extract.base import ExtractionInput, get_extractor, persist_facts
from stockintel.extract.rating import RatingExtractor
from stockintel.extract.reg30 import Reg30Extractor
from stockintel.llm.base import LLMError

SECTIONS = [
    SectionRecord(section_type="auditor_report_standalone", page_from=203, page_to=207, confidence=0.9),
    SectionRecord(section_type="kam_standalone", page_from=203, page_to=204, confidence=0.9),
    SectionRecord(section_type="balance_sheet_standalone", page_from=208, page_to=208, confidence=0.9),
]

AUDIT_ANSWER = {
    "opinions": [{
        "basis": "standalone", "opinion_type": "unmodified",
        "evidence": {"quote": "In our opinion and to the best of our information and according to the explanations given to us, the aforesaid standalone financial statements give the information required by the Companies Act, 2013", "page": 203},
    }],
    "matters": [
        {"basis": "standalone", "kind": "key_audit_matter", "summary": "Recognition of variable consideration in revenue",
         "evidence": {"quote": "recognition of variable consideration related to Revenue is considered as a key audit matter", "page": 205}},
        {"basis": "standalone", "kind": "caro_adverse_remark", "summary": "Delay in GST payments",
         "evidence": {"quote": "The Company has not been regular in depositing undisputed statutory dues including GST", "page": 206}},
        {"basis": "standalone", "kind": "key_audit_matter", "summary": "revenue amount",
         "evidence": {"quote": "Revenue from operations for the year ended March 31, 2026 amounted to Rs. 42,329.97 million.", "page": 204}},
    ],
    "auditors": [{
        "firm_name": "Price Waterhouse Chartered Accountants LLP", "firm_registration_no": "012754N/N500016",
        "partner_name": "Neeraj Sharma", "tenure_text": None,
        "evidence": {"quote": "For Price Waterhouse Chartered Accountants LLP Firm Registration Number: 012754N/N500016", "page": 207},
    }],
}


def test_audit_extractor_validates_and_rejects(gabriel_pages, fake_llm):
    llm = fake_llm([AUDIT_ANSWER])
    inp = ExtractionInput(pages=gabriel_pages, sections=SECTIONS, company_name="Gabriel India Limited", document_id=7)
    res = AuditExtractor().run(inp, llm)
    assert res.windows == 1 and len(llm.calls) == 1
    user = llm.calls[0][1]["content"]
    assert "=== Page 203 ===" in user and "=== Page 207 ===" in user and "=== Page 208 ===" not in user
    keys = sorted(f.key for f in res.facts)
    assert keys == ["auditor", "key_audit_matter", "opinion"]
    kam = next(f for f in res.facts if f.key == "key_audit_matter")
    assert kam.evidence.page == 204 and "corrected" in kam.validation_note  # cited 205, found on 204
    assert all(f.model == "fake:1b" and f.prompt_version == AUDIT_PROMPT.version for f in res.facts)
    rejected = {f.value["summary"]: f.validation_note for f in res.rejected}
    assert "not found" in rejected["Delay in GST payments"]  # invented CARO remark
    assert "42329.97" in rejected["revenue amount"]  # changed number
    assert all(not f.validated and f.confidence == 0.0 for f in res.rejected)


def test_audit_reads_only_auditor_pages_of_directors_report(fake_llm):
    pages = ["Board's report text about dividends."] * 3 + ["M/s ABC & Co. were appointed as Statutory Auditors for five years."]
    sections = [SectionRecord(section_type="directors_report", page_from=1, page_to=4)]
    llm = fake_llm([{"auditors": []}])
    AuditExtractor().run(ExtractionInput(pages=pages, sections=sections), llm)
    user = llm.calls[0][1]["content"]
    assert "=== Page 4 ===" in user and "=== Page 1 ===" not in user


def test_long_sections_are_split_into_windows(fake_llm, monkeypatch):
    pages = [f"Page {i} " + "independent auditor text " * 400 for i in range(1, 7)]
    sections = [SectionRecord(section_type="auditor_report_consolidated", page_from=1, page_to=6)]
    ex = AuditExtractor()
    monkeypatch.setattr(ex, "token_budget", lambda llm: 6000)
    llm = fake_llm(lambda msgs: {"opinions": []})
    res = ex.run(ExtractionInput(pages=pages, sections=sections), llm)
    assert res.windows >= 2 and len(llm.calls) == res.windows
    assert "consolidated" in llm.calls[0][1]["content"]


def test_llm_error_is_reported_not_raised(fake_llm):
    llm = fake_llm([LLMError("server down")])
    res = RatingExtractor().run(ExtractionInput(pages=["CRISIL rating rationale text"]), llm)
    assert res.facts == [] and "server down" in res.errors[0]


RATING_TEXT = """Rating Rationale
May 12, 2026 | Mumbai
Acme Gears Limited
Ratings reaffirmed at 'CRISIL A+/Stable/CRISIL A1'
Total Bank Loan Facilities Rated Rs.250 Crore
Long Term Rating CRISIL A+/Stable (Reaffirmed)
Key Rating Drivers & Detailed Description
Strengths: Established market position in industrial gears with healthy order book.
Weaknesses: Working capital intensive operations with high inventory days.
Liquidity: Adequate
Rating sensitivity factors
Upward factors: Revenue growth above 20% while sustaining operating margin above 18%.
Downward factors: Large debt-funded capital expenditure weakening the capital structure."""


def test_rating_extractor(fake_llm):
    answer = {
        "agency": {"name": "CRISIL", "evidence": {"quote": "Ratings reaffirmed at 'CRISIL A+/Stable/CRISIL A1'", "page": 1}},
        "instruments": [{"instrument": "Long Term Rating", "amount_text": "Rs.250 Crore", "rating": "CRISIL A+/Stable",
                         "outlook": "Stable", "action": "reaffirmed",
                         "evidence": {"quote": "Long Term Rating CRISIL A+/Stable (Reaffirmed)", "page": 1}}],
        "drivers": [{"kind": "weakness", "text": "working capital intensive",
                     "evidence": {"quote": "Working capital intensive operations with high inventory days.", "page": 1}}],
        "sensitivities": [
            {"direction": "upward", "text": "growth", "evidence": {"quote": "Revenue growth above 25% while sustaining operating margin above 18%.", "page": 1}},
            {"direction": "downward", "text": "debt capex", "evidence": {"quote": "Large debt-funded capital expenditure weakening the capital structure.", "page": 1}},
        ],
        "liquidity": {"assessment": "Adequate", "evidence": {"quote": "Liquidity: Adequate", "page": 1}},
    }
    res = RatingExtractor().run(ExtractionInput(pages=[RATING_TEXT], company_name="Acme Gears"), fake_llm([answer]))
    keys = sorted(f.key for f in res.facts)
    assert keys == ["agency", "instrument_rating", "key_driver", "liquidity", "sensitivity"]
    assert len(res.rejected) == 1 and res.rejected[0].value["direction"] == "upward"  # 25% is not in the text


REG30_TEXT = """Disclosure under Regulation 30 of SEBI (LODR) Regulations, 2015
Subject: Resignation of Chief Financial Officer
Mr. Rakesh Kumar has resigned from the position of Chief Financial Officer of the Company with effect from
June 30, 2026. In his letter he stated that he is resigning due to personal reasons and to pursue other opportunities.
Further, the Company has received an order worth Rs. 145 crore from Indian Railways for supply of gearboxes,
to be executed within 18 months."""


def test_reg30_extractor(fake_llm):
    answer = {"events": [
        {"event_type": "kmp_change", "summary": "CFO resigned", "person_name": "Mr. Rakesh Kumar", "role": "CFO",
         "change": "resignation", "stated_reason": "personal reasons and to pursue other opportunities",
         "evidence": {"quote": "he is resigning due to personal reasons and to pursue other opportunities", "page": 1}},
        {"event_type": "order_win", "summary": "Railway order", "counterparty": "Indian Railways", "value_text": "Rs. 145 crore",
         "execution_period": "18 months",
         "evidence": {"quote": "received an order worth Rs. 145 crore from Indian Railways for supply of gearboxes", "page": 1}},
        {"event_type": "acquisition", "summary": "invented",
         "evidence": {"quote": "The Company has acquired 100% stake in Gear Tech GmbH", "page": 1}},
    ]}
    res = Reg30Extractor().run(ExtractionInput(pages=[REG30_TEXT]), fake_llm([answer]))
    assert sorted(f.key for f in res.facts) == ["kmp_change", "order_win"]
    order = next(f for f in res.facts if f.key == "order_win")
    assert order.value["value_text"] == "Rs. 145 crore" and "person_name" not in order.value
    assert [f.key for f in res.rejected] == ["acquisition"]


def test_registry():
    assert isinstance(get_extractor("audit"), AuditExtractor)
    with pytest.raises(KeyError):
        get_extractor("nope")


@pytest.mark.db
def test_persist_facts_replaces(db_session, gabriel_pages, fake_llm):
    from sqlalchemy import select

    from stockintel.core import models as mdl

    company = mdl.Company(isin="INE0DOCS0001", name="Docs Test Co")
    db_session.add(company)
    db_session.flush()
    doc = mdl.Document(company_id=company.id, doc_type="annual_report", source="test", sha256="c" * 64)
    db_session.add(doc)
    db_session.flush()
    inp = ExtractionInput(pages=gabriel_pages, sections=SECTIONS)
    for _ in range(2):
        res = AuditExtractor().run(inp, fake_llm([AUDIT_ANSWER]))
        persist_facts(db_session, res, company_id=company.id, document_id=doc.id, include_rejected=True)
    rows = db_session.execute(select(mdl.ExtractedFact).where(mdl.ExtractedFact.document_id == doc.id)).scalars().all()
    assert len(rows) == 5 and sum(r.validated for r in rows) == 3
    assert all(r.prompt_version == AUDIT_PROMPT.version for r in rows)
