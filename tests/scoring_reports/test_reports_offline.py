"""Markdown rendering (snapshot), PDF build, narrative number check with a mocked LLM."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pymupdf
import pytest

from stockintel.llm.base import LLMError
from stockintel.reports import narrative as nar
from stockintel.reports.fact_pack import diff_fact_packs
from stockintel.reports.pdf import markdown_to_pdf
from stockintel.reports.render import DISCLAIMER, render_alerts, render_company, render_digest

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "scoring_reports"
SNAPSHOT = FIX / "company_report_snapshot.md"


def pack() -> dict:
    return json.loads((FIX / "fact_pack_sample.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- Markdown


def test_company_markdown_snapshot():
    md = render_company(pack(), None)
    if not SNAPSHOT.exists():  # first run writes the snapshot; review it, then keep it in git
        SNAPSHOT.write_text(md, encoding="utf-8")
    assert md == SNAPSHOT.read_text(encoding="utf-8")


def test_company_markdown_structure():
    md = render_company(pack(), None)
    assert md.rstrip().endswith(DISCLAIMER)
    order = ["1. Snapshot", "2. Summary", "3. Business and growth", "4. Management", "5. People and governance",
             "6. Regulatory, ratings, flags", "7. M&A and capital allocation", "8. Supply chain and customers",
             "9. Order book", "10. Financials vs peers", "11. Market position", "12. Valuation",
             "13. Third-party views", "14. Sources"]
    pos = [md.index(f"## {h}") for h in order]
    assert pos == sorted(pos)
    assert "Narrative pending" in md
    assert "| Revenue | 520.6 | 638.9 |" in md  # INR -> crore from the fact pack
    assert "[S3]" in md and "[S1] ICRA rating rationale" in md
    assert "Total score (0-100) | 58.4 (data coverage 75%)" in md
    assert "Receivables grew 17.9%" in md
    assert "Total: 55.00 -> 58.40" in md


def test_narrative_text_is_inserted():
    narr = {"summary": {"status": "ok", "text": "The company is profitable."}}
    md = render_company(pack(), narr)
    assert "The company is profitable." in md
    assert md.count("Narrative pending") == 5


def test_digest_and_alerts_render():
    data = {"as_of": "2026-12-11", "scored": 10, "tier_c": 50,
            "rules": {"min_total_score": 65, "min_coverage": 0.5, "exclude": ["exclude"]},
            "shortlist": [{"rank": 1, "name": "A Ltd", "symbol": "A", "isin": "X", "industry": "Ind", "total": 71.2,
                           "coverage": 0.8, "warning_flags": 0}],
            "top_scores": [], "new_flags": [{"severity": "warning", "company": "B Ltd", "symbol": "B", "title": "T",
                                             "summary": "S"}],
            "closed_flags": [], "rating_changes": [], "upcoming": []}
    md = render_digest(data)
    assert "| 1 | A Ltd (A) | Ind | 71.2 | 80% | 0 |" in md and md.rstrip().endswith(DISCLAIMER)
    al = render_alerts({"as_of": "2026-12-11", "days": 1, "new_flags": [], "ratings": [], "surveillance": [],
                        "announcements": []})
    assert "No new flags." in al and al.rstrip().endswith(DISCLAIMER)


def test_diff_fact_packs():
    old, new = pack(), pack()
    old["scores"]["total"] = 50.0
    old["flags"]["open"] = [{"rule_id": "late_filings", "title": "Late", "severity": "warning"}]
    new["third_party"] = [{"title": "Initiating coverage", "publisher": "X"}]
    kinds = {(c["kind"], c["item"]) for c in diff_fact_packs(old, new)}
    assert ("score", "total") in kinds
    assert ("flag_opened", "receivables_outgrow_sales") in kinds
    assert ("flag_closed", "late_filings") in kinds
    assert ("third_party", "X") in kinds


# --------------------------------------------------------------------------- PDF


def test_pdf_builds_with_page_numbers(tmp_path):
    md = render_company(pack(), None)
    out = tmp_path / "r.pdf"
    n = markdown_to_pdf(md, out, title="Sample")
    doc = pymupdf.open(out)
    assert doc.page_count == n and 2 <= n <= 8
    text = "".join(p.get_text() for p in doc)
    assert "Sample Gears Ltd (SAMPLE)" in text and "1. Snapshot" in text and "14. Sources" in text
    assert f"Page 1 of {n}" in doc[0].get_text()
    assert DISCLAIMER in doc[-1].get_text()
    assert "638.9" in text  # table cell


def test_pdf_page_count_grows_with_content(tmp_path):
    short = markdown_to_pdf("# T\n\nshort\n", tmp_path / "a.pdf")
    table = "| a | b |\n|---|---|\n" + "\n".join(f"| r{i} | {i} |" for i in range(400))
    long_n = markdown_to_pdf(table, tmp_path / "b.pdf")
    assert short == 1 and long_n > 3


# --------------------------------------------------------------------------- narrative


class FakeLLM:
    def __init__(self, text: str | None = None, error: bool = False):
        self.text, self.error, self.calls = text, error, []

    def structured(self, task, messages, schema, **kw):
        self.calls.append((task, messages))
        if self.error:
            raise LLMError("model failed")
        return schema(text=self.text)

    def model_for(self, task):
        return "fake-model"


def test_number_check_drops_invented_numbers():
    allowed = nar.allowed_numbers(pack())
    text, dropped = nar.check_numbers(
        "Quarterly revenue was INR 638.9 crore. EBITDA margin reached 23.15%. "
        "Management targets 37% growth next year. The stock trades at 40.4x earnings. It has one warning flag.",
        allowed)
    assert "638.9" in text and "23.15%" in text and "40.4x" in text and "one warning flag" in text
    assert dropped == ["Management targets 37% growth next year."]


def test_number_ok_rounding():
    assert nar.number_ok("40.4", [40.36])
    assert not nar.number_ok("40.5", [40.36])
    assert nar.number_ok("9,874.7", [98747000000.0 / 1e7])


def test_write_narrative_with_mocked_llm():
    llm = FakeLLM("Revenue rose to INR 638.9 crore in the September quarter. Profit will double to 999 crore.")
    out = nar.write_narrative(pack(), llm, sections=["summary", "financials"])
    assert out["summary"]["status"] == "ok"
    assert "638.9" in out["summary"]["text"] and "999" not in out["summary"]["text"]
    assert out["summary"]["dropped"] and out["summary"]["model"] == "fake-model"
    task, messages = llm.calls[0]
    assert task == "narrative" and "Facts (JSON)" in messages[1]["content"]
    assert re.search(r"report_narrative-[0-9a-f]{8}", out["summary"]["prompt_version"])


def test_write_narrative_pending_and_error():
    assert nar.write_narrative(pack(), use_llm=False)["summary"]["status"] == "pending"
    out = nar.write_narrative(pack(), FakeLLM(error=True), sections=["summary"])
    assert out["summary"]["status"] == "error"
    out = nar.write_narrative(pack(), FakeLLM("It grew 77% and 88%."), sections=["valuation"])
    assert out["valuation"]["status"] == "error" and out["valuation"]["text"] == ""


def test_write_narrative_llm_unavailable(monkeypatch):
    class Down:
        def is_available(self, task):
            return False

    import stockintel.llm.gateway as gw

    monkeypatch.setattr(gw, "get_llm", lambda: Down())
    out = nar.write_narrative(pack())
    assert all(v["status"] == "pending" for v in out.values())


@pytest.mark.parametrize("value,expected", [(None, "n/a"), (12345678.0, "1.2")])
def test_crore_filter(value, expected):
    from stockintel.reports.render import crore

    assert crore(value) == expected
