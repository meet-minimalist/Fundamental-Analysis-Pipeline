from __future__ import annotations

from datetime import date

import pytest

from stockintel.extract.base import ExtractionInput
from stockintel.extract.guidance import (
    GuidanceExtractor,
    parse_due_period,
    parse_target,
    same_guidance,
    speaker_before,
    to_guidance_records,
)

from .conftest import load_fixture

CALL = date(2026, 10, 22)  # a Q2 FY27 call


@pytest.mark.parametrize(
    "text, expected",
    [
        ("by FY27", date(2027, 3, 31)),
        ("FY2027", date(2027, 3, 31)),
        ("by FY '30", date(2030, 3, 31)),
        ("FY2026-27", date(2027, 3, 31)),
        ("in 2027-28", date(2028, 3, 31)),
        ("Q3 FY27", date(2026, 12, 31)),
        ("Q1FY2028", date(2027, 6, 30)),
        ("H1 FY28", date(2027, 9, 30)),
        ("H2", date(2027, 3, 31)),
        ("second half", date(2027, 3, 31)),
        ("Q4", date(2027, 3, 31)),
        ("next quarter", date(2026, 12, 31)),
        ("next two quarters", date(2027, 3, 31)),
        ("this year", date(2027, 3, 31)),
        ("current fiscal", date(2027, 3, 31)),
        ("next year", date(2028, 3, 31)),
        ("over the next 3 years", date(2030, 3, 31)),
        ("by March 2027", date(2027, 3, 31)),
        ("Dec'26", date(2026, 12, 31)),
        ("by 2030", date(2030, 3, 31)),
        ("in the medium term", None),
        (None, None),
    ],
)
def test_parse_due_period(text, expected):
    assert parse_due_period(text, CALL) == expected


def test_parse_due_period_h1_past_goes_to_next_year():
    # In a Q2 call (Oct), "H1" has ended: the next H1 is meant.
    assert parse_due_period("H1", date(2026, 11, 20)) == date(2027, 9, 30)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("15-18% revenue growth", (15.0, 18.0, "pct")),
        ("EBIT margin in the range of 22% to 24%", (22.0, 24.0, "pct")),
        ("at least 20% growth", (20.0, None, "pct")),
        ("up to 10%", (None, 10.0, "pct")),
        ("capex of Rs 500 crore in FY27", (500.0, 500.0, "inr_cr")),
        ("INR5,000 crores top line by 2030", (5000.0, 5000.0, "inr_cr")),
        ("Rs 250 lakh", (2.5, 2.5, "inr_cr")),
        ("100 bps margin improvement", (100.0, 100.0, "bps")),
        ("capacity of 500 MW", (500.0, 500.0, "mw")),
        ("double the revenue in 3 years", (None, None, None)),
    ],
)
def test_parse_target(text, expected):
    assert parse_target(text) == expected


def test_speaker_before():
    page = "Moderator: next question.\nChintan Shah: So in terms of the guidance, we are looking for 15% growth."
    assert speaker_before(page, "we are looking for 15% growth") == "Chintan Shah"


def _elecon_input() -> ExtractionInput:
    fx = load_fixture("elecon_q2fy27_transcript")
    return ExtractionInput(pages=fx["page_list"], doc_type="transcript", document_id=1, company_name=fx["company"],
                           isin=fx["isin"], period_end=date.fromisoformat(fx["period_end"]))


def test_guidance_extractor_with_mocked_llm(fake_llm):
    inp = _elecon_input()
    answer = {"guidance": [
        {"metric": "revenue_growth", "target_text": "somewhere around 15%", "period_text": "H2",
         "evidence": {"quote": "we are looking for mid-double-digit revenue growth, and this can be somewhere around "
                               "15% in that range", "page": 8}},
        {"metric": "ebitda_margin", "target_text": "in the range of 22% to 24%", "period_text": "throughout the year",
         "speaker": "Kaushik Patel",
         "evidence": {"quote": "we will maintain our margin throughout the year that is in the range of 22% to 24%",
                      "page": 9}},
        {"metric": "revenue", "target_text": "INR5,000 crores", "period_text": "by 2030",
         "evidence": {"quote": "the target of INR5,000 crores by 2030", "page": 16}},
        # invented: not in the document -> rejected by the evidence validator
        {"metric": "capex", "target_text": "Rs 900 crore", "period_text": "FY28",
         "evidence": {"quote": "we will spend Rs 900 crore on a new plant in Gujarat next year", "page": 9}},
    ]}
    llm = fake_llm(lambda _msgs: answer)
    res = GuidanceExtractor().run(inp, llm)
    assert len(res.facts) == 3 and len(res.rejected) == 1
    assert res.rejected[0].key == "capex"
    recs = to_guidance_records(res, inp, made_on=CALL)
    by = {r.metric: r for r in recs}
    g = by["revenue_growth"]
    assert (g.target_low, g.target_high, g.unit) == (15.0, 15.0, "pct")
    assert g.due_period_end == date(2027, 3, 31)
    assert g.speaker == "Chintan Shah"  # from the page text, the LLM gave none
    m = by["ebitda_margin"]
    assert (m.target_low, m.target_high) == (22.0, 24.0) and m.speaker == "Kaushik Patel"
    assert m.due_period_end == date(2027, 3, 31)  # "throughout the year" -> this fiscal year
    assert by["revenue"].target_low == 5000.0 and by["revenue"].due_period_end == date(2030, 3, 31)
    assert all(r.model == "fake:1b" and r.prompt_version.startswith("guidance-") for r in recs)


def test_numbers_not_in_quote_are_dropped(fake_llm):
    inp = _elecon_input()
    answer = {"guidance": [{"metric": "revenue_growth", "target_text": "around 25%", "period_text": "H2",
                            "evidence": {"quote": "we are looking for mid-double-digit revenue growth", "page": 8}}]}
    res = GuidanceExtractor().run(inp, fake_llm([answer] * 5))
    recs = to_guidance_records(res, inp, made_on=CALL)
    assert recs and recs[0].target_low is None and recs[0].target_high is None


def test_same_guidance():
    a = {"metric": "revenue_growth", "target_text": "around 15% growth", "target_low": 15.0, "target_high": 15.0,
         "unit": "pct", "due_period_end": date(2027, 3, 31)}
    assert same_guidance(a, {**a, "target_text": "15% revenue growth in H2"})
    assert not same_guidance(a, {**a, "due_period_end": date(2028, 3, 31)})
    assert not same_guidance(a, {**a, "metric": "ebitda_margin"})
    t = {"metric": "plant_commissioning", "target_text": "new Sanand plant to start production", "target_low": None,
         "target_high": None, "unit": None, "due_period_end": None}
    assert same_guidance(t, {**t, "target_text": "the new Sanand plant will start production"})
