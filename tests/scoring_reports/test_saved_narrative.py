import json
from datetime import date

from stockintel.reports.narrative import load_saved, saved_path

ISIN = "INE000NARR01"


def test_saved_narrative_is_checked_against_the_current_facts(tmp_path):
    p = saved_path(tmp_path, ISIN)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"as_of": "2026-12-25", "model": "m", "sections": {
        "summary": "Margin is 18.8 percent. Debt is 777.7 crore."}}), encoding="utf-8")
    pack = {"metrics": {"margin": 18.84}}
    out = load_saved(tmp_path, ISIN, date(2026, 12, 26), pack)
    assert out["summary"]["text"] == "Margin is 18.8 percent." and len(out["summary"]["dropped"]) == 1
    assert out["valuation"]["status"] == "pending"
    assert load_saved(tmp_path, ISIN, date(2027, 6, 1), pack) is None  # too old
    assert load_saved(tmp_path, "INE000NARR02", date(2026, 12, 26), pack) is None
