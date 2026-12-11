from __future__ import annotations

from pathlib import Path

from stockintel.extract.eval import evaluate_case, load_case, run_golden, summarize

GOLDEN = Path(__file__).parents[1] / "golden"

PERFECT = {
    "opinions": [{"basis": "standalone", "opinion_type": "unmodified", "evidence": {
        "quote": "In our opinion and to the best of our information and according to the explanations given to us", "page": 203}}],
    "matters": [{"basis": "standalone", "kind": "key_audit_matter", "summary": "Recognition of variable consideration related to revenue",
                 "evidence": {"quote": "recognition of variable consideration related to Revenue is considered as a key audit matter", "page": 204}}],
    "auditors": [{"firm_name": "Price Waterhouse Chartered Accountants LLP", "firm_registration_no": "012754N/N500016",
                  "evidence": {"quote": "Firm Registration Number: 012754N/N500016", "page": 207}}],
}


def test_golden_case_loads():
    case = load_case(GOLDEN / "cases" / "gabriel_fy26_audit.yaml")
    assert case.module == "audit" and len(case.expected) == 3
    assert len(case.inp.pages) == 207 and "In our opinion" in case.inp.pages[202]


def test_run_golden_perfect(fake_llm):
    report = run_golden(GOLDEN, fake_llm(lambda msgs: PERFECT), module="audit")
    total = report["total"]
    assert total["recall"] == 1.0 and total["precision"] == 1.0
    assert total["quote_match_rate"] == 1.0 and total["page_accuracy"] == 1.0


def test_metrics_with_errors(fake_llm):
    from stockintel.extract.audit import AuditExtractor

    answer = {
        "opinions": [{"basis": "standalone", "opinion_type": "qualified", "evidence": {
            "quote": "In our opinion and to the best of our information and according to the explanations given to us", "page": 203}}],
        "matters": [{"basis": "standalone", "kind": "key_audit_matter", "summary": "variable consideration",
                     "evidence": {"quote": "recognition of variable consideration related to Revenue is considered as a key audit matter", "page": 204}},
                    {"basis": "standalone", "kind": "going_concern", "summary": "invented",
                     "evidence": {"quote": "material uncertainty exists that may cast significant doubt", "page": 205}}],
        "auditors": [],
    }
    case = load_case(GOLDEN / "cases" / "gabriel_fy26_audit.yaml")
    res = AuditExtractor().run(case.inp, fake_llm([answer]))
    m = evaluate_case(case, res)
    assert m.matched == 1 and m.recall == round(1 / 3, 3) and m.precision == 0.5  # wrong opinion type
    assert m.rejected == 1 and m.quote_match_rate == round(2 / 3, 3)
    assert summarize([m])["matched"] == 1
