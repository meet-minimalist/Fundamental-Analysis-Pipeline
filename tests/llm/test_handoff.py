"""File handoff backend: requests are recorded, answers go through the normal validation."""

import json

from stockintel.extract.base import ExtractionInput, get_extractor
from stockintel.llm.handoff import RecordingLLM, ReplayLLM

PAGES = ["CARE Ratings Limited\nLong term bank facilities 100.00 CARE A; Stable Reaffirmed"]


def _inp():
    return ExtractionInput(pages=PAGES, doc_type="rating_rationale", company_name="Test Ltd")


def _record():
    rec = RecordingLLM()
    get_extractor("rating").run(_inp(), rec)
    return rec.requests


def test_replay_stores_true_quotes_and_rejects_invented_ones(tmp_path):
    (req,) = _record()
    for quote, good in (("CARE Ratings Limited", 1), ("ICRA has withdrawn the rating of the company", 0)):
        answer = {"agency": {"name": "CARE", "evidence": {"quote": quote, "page": 1}}}
        (tmp_path / f"{req.key}.json").write_text(json.dumps(answer), encoding="utf-8")
        res = get_extractor("rating").run(_inp(), ReplayLLM(model="reader-x", answers_dir=tmp_path))
        assert not res.errors
        assert (len(res.facts), len(res.rejected)) == (good, 1 - good)
        assert res.model == "reader-x"


def test_missing_or_invalid_answer_is_an_error(tmp_path):
    (req,) = _record()
    llm = ReplayLLM(answers_dir=tmp_path)
    assert get_extractor("rating").run(_inp(), llm).errors
    assert llm.missing == [req.key]
    (tmp_path / f"{req.key}.json").write_text("not json", encoding="utf-8")
    assert get_extractor("rating").run(_inp(), llm).errors


def test_window_size_changes_the_key():
    long = ExtractionInput(pages=["word " * 3000] * 4, doc_type="rating_rationale")
    a, b = RecordingLLM(window_tokens=4000), RecordingLLM(window_tokens=50000)
    for llm in (a, b):
        get_extractor("rating").run(long, llm)
    assert len(a.requests) > len(b.requests) == 1
