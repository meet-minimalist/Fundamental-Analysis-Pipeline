from __future__ import annotations

from datetime import date

import pytest

from stockintel.analytics.timeseries import FinData
from stockintel.analytics.tone import QuarterTone, tone_consistency, tone_metric
from stockintel.extract import management_tone as mt
from stockintel.extract.base import ExtractionInput

from .conftest import load_fixture


def _pages(name: str) -> list[str]:
    return load_fixture(name)["page_list"]


@pytest.mark.parametrize(
    "name, management, qa_page",
    [
        ("fincables_q2fy27_transcript", {"Mahesh Viswanathan", "Sachin Naik"}, 5),
        ("clean_q2fy27_transcript", {"Pratik Bora", "Siddharth Sikchi"}, 4),
        ("elecon_q2fy27_transcript", {"Prayasvin Patel", "Chintan Shah", "Dipak Dalwadi"}, 7),
    ],
)
def test_split_transcript_real(name, management, qa_page):
    parts = mt.split_transcript(_pages(name))
    assert management <= parts.management
    assert parts.qa_start_page == qa_page
    assert len(parts.analysts) >= 3 and len(parts.pairs) >= 10
    assert not parts.management & parts.analysts
    assert all(p.question and p.answer for p in parts.pairs)
    # cover-letter lines and the IR host are not management
    assert not {"Encl", "Registered Office", "Pranay Premkumar"} & parts.management


def test_wordlist_scorer_and_negation():
    s = mt.WordListScorer()
    pos, neg, neutral, negated = s.score([
        "We delivered strong growth and record margins.",
        "Demand was weak and margins declined.",
        "The board met on Tuesday in Mumbai.",
        "We do not see any weakness in demand.",
    ])
    assert pos > 0 > neg and neutral == 0.0 and negated > 0


def test_hedging_rate():
    assert mt.hedging_rate("") is None
    assert mt.hedging_rate("We may see some impact, it depends on demand. Revenue grew.") == pytest.approx(
        100 * 2 / 11, abs=0.01)


def test_finbert_fallback_when_model_cannot_load(monkeypatch):
    monkeypatch.setenv("STOCKINTEL_TONE_FINBERT", "1")

    def broken_loader(model, device):
        raise OSError("cannot download ProsusAI/finbert")

    scorer = mt.get_scorer(loader=broken_loader)
    assert isinstance(scorer, mt.WordListScorer)
    assert scorer.method.startswith("wordlist (finbert unavailable: OSError")


def test_finbert_path_uses_loader(monkeypatch):
    monkeypatch.setenv("STOCKINTEL_TONE_FINBERT", "1")

    class Fake:
        method = "finbert:fake"

        def __init__(self, model, device):
            self.model = model

        def score(self, texts):
            return [0.5 for _ in texts]

    scorer = mt.get_scorer(loader=Fake)
    assert scorer.method == "finbert:fake" and scorer.model == "ProsusAI/finbert"
    a = mt.analyze_tone(_pages("clean_q2fy27_transcript"), scorer)
    assert a.tone_score == 0.5 and a.method == "finbert:fake"


def test_analyze_tone_real_transcript():
    a = mt.analyze_tone(_pages("fincables_q2fy27_transcript"))
    assert a.method.startswith("wordlist")
    assert a.n_sentences > 100
    assert -1 <= a.tone_score <= 1 and a.remarks_tone is not None and a.answers_tone is not None
    assert a.hedging_rate > 0


def _inp(name: str) -> ExtractionInput:
    fx = load_fixture(name)
    return ExtractionInput(pages=fx["page_list"], doc_type="transcript", document_id=7, company_name=fx["company"],
                           period_end=date.fromisoformat(fx["period_end"]))


def test_extract_tone_with_evasive_answers(fake_llm):
    inp = _inp("elecon_q2fy27_transcript")
    answer = {"evasive": [
        {"analyst": "Garvit Goyal", "question": "revenue target", "kind": "partial", "reason": "No number for FY27.",
         "evidence": {"quote": "we just say that we are looking for mid-double-digit revenue growth", "page": 8}},
        {"analyst": "X", "question": "orders", "kind": "deflection", "reason": "invented",
         "evidence": {"quote": "we will not comment on the order from the Indian Navy at this point", "page": 9}},
    ]}
    res = mt.extract_tone(inp, llm=fake_llm(lambda _m: answer))
    keys = [f.key for f in res.facts]
    assert keys[0] == "tone_summary" and keys.count("evasive_answer") == 1
    assert len(res.rejected) == 1  # the invented quote
    summary = res.facts[0].value
    assert summary["evasive_count"] == 1 and summary["evasive_checked"] is True
    assert summary["period_end"] == "2026-09-30"
    assert set(summary) >= {"tone_score", "hedging_rate", "remarks_tone", "answers_tone", "method"}
    assert res.facts[0].evidence.page is not None


def test_extract_tone_without_llm():
    res = mt.extract_tone(_inp("clean_q2fy27_transcript"), use_llm=False)
    assert [f.key for f in res.facts] == ["tone_summary"]
    v = res.facts[0].value
    assert v["evasive_count"] is None and v["evasive_checked"] is False and v["tone_score"] is not None


def _fd(pat_by_quarter: dict[date, float]) -> FinData:
    return FinData([{"period_end": d, "period_type": "Q", "basis": "standalone", "statement": "pl",
                     "line_item": "profit_after_tax", "dimension": "", "value": v, "unit": "INR"}
                    for d, v in pat_by_quarter.items()])


def test_tone_consistency():
    qs = [date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31), date(2026, 3, 31)]
    prev = {date(2024, 6, 30): 100, date(2024, 9, 30): 100, date(2024, 12, 31): 100, date(2025, 3, 31): 100}
    # results: up, down, up, down; tone follows results -> agreement 1
    fd = _fd({**prev, qs[0]: 120, qs[1]: 80, qs[2]: 130, qs[3]: 90})
    tones = [QuarterTone(q, t) for q, t in zip(qs, (0.4, 0.1, 0.45, 0.12), strict=True)]
    v, d = tone_consistency(tones, fd)
    assert d["agreement"] == 1.0 and d["optimism_with_bad_results"] == 0
    assert v == pytest.approx(100 * (0.6 + 0.4 * d["stability"]), abs=0.05)
    # same results, tone upbeat when results fall -> low agreement
    bad = [QuarterTone(q, t) for q, t in zip(qs, (0.1, 0.4, 0.12, 0.45), strict=True)]
    v2, d2 = tone_consistency(bad, fd)
    assert d2["agreement"] == 0.0 and d2["optimism_with_bad_results"] == 2 and v2 < v
    rec = tone_metric("INE0MGMT0001", tones[:2], fd, qs[-1], "standalone")
    assert rec.value is None and "needs 3 quarters" in rec.meta["reason"]
