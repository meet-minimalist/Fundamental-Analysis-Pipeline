from __future__ import annotations

from datetime import date

import pytest

from stockintel.analytics.people import roles_from_facts
from stockintel.core.contracts import SectionRecord
from stockintel.extract.base import ExtractionInput
from stockintel.extract.director_profiles import (
    DirectorProfilesExtractor,
    normalize_role,
    parse_age,
    parse_date_text,
    parse_years,
    scan_dins,
)
from stockintel.extract.remuneration import RemunerationExtractor, parse_amount_inr

from .conftest import load_fixture


def _cupid() -> ExtractionInput:
    fx = load_fixture("cupid_ar_din_pages")
    return ExtractionInput(
        pages=fx["page_list"], doc_type="annual_report", document_id=3, company_name=fx["company"],
        period_end=date(2026, 3, 31),
        sections=[SectionRecord(section_type="agm_notice", page_from=15, page_to=20),
                  SectionRecord(section_type="directors_report", page_from=20, page_to=26),
                  SectionRecord(section_type="corporate_governance", page_from=56, page_to=69)],
    )


def test_parsers():
    assert parse_age("58 years", None) == 58
    assert parse_age("Date of birth: 12.08.1970", date(2026, 3, 31)) == 55
    assert parse_years("over 25 years of experience") == 25
    assert parse_years("three decades") == 30
    assert parse_date_text("12th August, 2019") == date(2019, 8, 12)
    assert parse_date_text("August 12, 2019") == date(2019, 8, 12)
    assert parse_date_text("2019-08-12") == date(2019, 8, 12)
    assert normalize_role("Chairman & Managing Director") == ["md", "chairman", "director"]
    assert normalize_role("Non-Executive Independent Director") == ["independent_director"]
    assert normalize_role("Non-Executive Non-Independent Director") == ["director"]
    assert normalize_role("Chief Financial Officer") == ["cfo"]
    assert parse_amount_inr("125.40", "Rs. in Lakhs") == pytest.approx(12_540_000)
    assert parse_amount_inr("1.2 crore") == pytest.approx(12_000_000)


def test_scan_dins_real_pages():
    facts = scan_dins(_cupid().pages, date(2026, 3, 31))
    by_din = {f.value["din"]: f for f in facts}
    assert {"05172221", "01237902", "07363916", "07110900"} <= set(by_din)
    assert by_din["07363916"].value["gender"] == "female"
    assert all(f.validated and f.evidence.page for f in facts)
    assert not any("Mumbai" in f.value["name"] for f in facts)
    roles = roles_from_facts("INE0MGMT0001", facts)
    assert any(r.role == "independent_director" for r in roles)


def test_director_profiles_extractor(fake_llm):
    inp = _cupid()
    p24 = inp.pages[23]
    assert "Smeeta Bhatkal" in p24
    start = p24.index("Smeeta Bhatkal")
    quote = " ".join(p24[max(0, start - 4) : start + 40].split())
    answer = {"people": [
        {"name": "Ms. Smeeta Bhatkal", "din": "07363916", "role": "Independent Director", "gender_hint": "Ms",
         "experience_text": "over 20 years", "other_directorships": ["ABC Limited"],
         "evidence": {"quote": quote, "page": 24}},
        {"name": "Mr. Invented Person", "din": "99999999", "role": "Managing Director",
         "evidence": {"quote": "Mr. Invented Person has led the company for 40 years as its founder", "page": 24}},
    ]}
    res = DirectorProfilesExtractor().run(inp, fake_llm(lambda _m: answer))
    assert len(res.facts) == 1 and len(res.rejected) == 1
    v = res.facts[0].value
    assert v["din"] == "07363916" and v["roles"] == ["independent_director"] and v["gender"] == "female"
    assert v["experience_years"] == 20 and v["other_directorships"] == ["ABC Limited"]
    roles = roles_from_facts("INE0MGMT0001", res.facts + scan_dins(inp.pages))
    smeeta = [r for r in roles if r.person.din == "07363916"]
    assert len(smeeta) == 1 and smeeta[0].person.profile["source"] == "annual_report"


def test_remuneration_extractor_rejects_bad_quotes(fake_llm):
    inp = ExtractionInput(
        pages=["Remuneration of directors\nName Designation Remuneration (Rs. in Lakhs) Ratio to median\n"
               "Mr. A. Shah Managing Director 125.40 45.2\nMr. B. Rao CFO 60.10 21.7"],
        doc_type="annual_report", document_id=4, period_end=date(2026, 3, 31),
        sections=[SectionRecord(section_type="directors_report", page_from=1, page_to=1)],
    )
    answer = {"items": [
        {"name": "A. Shah", "designation": "Managing Director", "amount_text": "125.40", "unit_text": "Rs. in Lakhs",
         "ratio_to_median_text": "45.2", "is_promoter": True,
         "evidence": {"quote": "Mr. A. Shah Managing Director 125.40 45.2", "page": 1}},
        {"name": "B. Rao", "designation": "CFO", "amount_text": "80.00", "unit_text": "Rs. in Lakhs",
         "evidence": {"quote": "Mr. B. Rao CFO 80.00 21.7", "page": 1}},  # changed number -> rejected
    ]}
    res = RemunerationExtractor().run(inp, fake_llm(lambda _m: answer))
    assert len(res.facts) == 1 and len(res.rejected) == 1
    v = res.facts[0].value
    assert v["amount_inr"] == pytest.approx(12_540_000) and v["ratio_to_median"] == 45.2


def test_remuneration_reads_annexures_but_not_the_accounts():
    pay = "Remuneration paid to Executive Directors\nMr. A 1,25,40,000\nMr. B 60,10,000\nMr. C 50,10,000\nMr. D 40,10,000"
    inp = ExtractionInput(
        pages=["Nomination and Remuneration Policy: remuneration of directors is on the website.", pay, pay],
        doc_type="annual_report", document_id=5, period_end=date(2026, 3, 31),
        sections=[SectionRecord(section_type="brsr", page_from=2, page_to=2),
                  SectionRecord(section_type="notes_standalone", page_from=3, page_to=3)],
    )
    assert RemunerationExtractor().select_ranges(inp) == [("pay pages", None, [2])]
