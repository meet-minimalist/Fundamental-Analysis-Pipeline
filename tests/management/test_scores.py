from __future__ import annotations

from datetime import date

import pytest

from stockintel.analytics import governance as gov
from stockintel.analytics import transparency as tr
from stockintel.analytics.people import (
    ActionRow,
    PeopleEvent,
    PersonInfo,
    distressed_directorships,
    merge_changes,
    pay_vs_profit,
    regulatory_links,
    resignation_summary,
)

QS = [date(2025, 12, 31), date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30)]


def test_transparency_full_marks():
    inp = tr.TransparencyInputs(
        quarters=QS, transcripts={q: q.replace(day=28) if q.month != 12 else date(2026, 2, 10) for q in QS},
        presentations=set(QS), has_segments=True, guidance=[(True, True)], overdue_events=0, clarifications=0,
        restated=False, audit_findings=[], fines=0,
    )
    comps = tr.components(inp)
    value, coverage = tr.score(comps)
    assert value == 100.0 and coverage == 1.0


def test_transparency_components():
    inp = tr.TransparencyInputs(
        quarters=QS,
        transcripts={QS[0]: date(2026, 2, 12), QS[2]: date(2026, 9, 15)},  # Q1 FY27 call uploaded late
        results_dates={QS[0]: date(2026, 2, 5), QS[2]: date(2026, 8, 10)},
        presentations={QS[0]},
        has_segments=False, guidance=[(True, True), (False, False)], overdue_events=2, clarifications=1,
        restated=True, audit_findings=["emphasis_of_matter"], fines=6,
    )
    c = tr.components(inp)
    assert c["concall_held"]["score"] == 0.5
    assert c["transcript_on_time"]["score"] == 0.5 and c["transcript_on_time"]["late"] == ["FY27Q1"]
    assert c["presentation"]["score"] == 0.25
    assert c["segment_detail"]["score"] == 0.5
    assert c["guidance_specificity"]["score"] == 0.5
    assert c["filings_on_time"]["score"] == 0.5
    assert c["exchange_clarifications"]["score"] == pytest.approx(0.667, abs=0.001)
    assert c["restatements"]["score"] == 0.0
    assert c["auditor_opinion"]["score"] == 0.7
    assert c["exchange_fines"]["score"] == 0.0
    value, coverage = tr.score(c)
    assert 0 < value < 60 and coverage == 1.0
    rec = tr.transparency_metric("INE0MGMT0001", inp, QS[-1], "standalone")
    assert rec.metric == "transparency_score" and rec.meta["components"]["restatements"]["restated"] is True


def test_transparency_missing_data_is_left_out():
    inp = tr.TransparencyInputs(quarters=QS, transcripts={q: q for q in QS}, presentations=set(QS))
    c = tr.components(inp)
    assert c["filings_on_time"]["score"] is None and c["auditor_opinion"]["score"] is None
    value, coverage = tr.score(c)
    assert value == 100.0 and coverage == pytest.approx(0.35)


def test_governance_score():
    good = gov.GovernanceInputs(directors=8, independent=4, chair="independent", women=1, pay_pct_pat=1.5,
                                auditor_resigned_with_concerns=False, auditor_resignations=0, auditor_changes=0,
                                rpt_pct_revenue=2, pledge_pct=0, fines=0, id_resignations=0, cfo_changes=1,
                                cs_changes=0, person_actions_confirmed=0, person_actions_review=0,
                                distressed_directorships=0)
    v, cov = gov.score(gov.components(good))
    assert v == 100.0 and cov == 1.0
    bad = gov.GovernanceInputs(directors=6, independent=1, chair="executive", women=0, pay_pct_pat=12,
                               auditor_resigned_with_concerns=True, auditor_resignations=1, auditor_changes=2,
                               rpt_pct_revenue=25, pledge_pct=60, fines=3, id_resignations=2, cfo_changes=3,
                               cs_changes=1, person_actions_confirmed=1, person_actions_review=0,
                               distressed_directorships=1)
    c = gov.components(bad)
    assert c["board_independence"]["score"] == pytest.approx(0.3, abs=0.01)
    assert c["ceo_chair_split"]["score"] == 0.3 and c["auditor"]["score"] == 0.0
    assert c["resignations"]["score"] == pytest.approx(0.1)
    v2, _ = gov.score(c)
    assert v2 < 15
    partial = gov.GovernanceInputs(directors=6, independent=3, pledge_pct=10)
    v3, cov3 = gov.score(gov.components(partial))
    assert cov3 == pytest.approx(0.35) and v3 == pytest.approx(100 * (0.2 * 1 + 0.15 * 0.8) / 0.35, abs=0.01)
    rec = gov.governance_metric("INE0MGMT0001", partial, QS[-1], "standalone", {"people": {"people": 0}})
    assert rec.meta["components"]["pledge"]["pledge_pct"] == 10 and rec.meta["people"] == {"people": 0}


def test_board_facts():
    people = [
        PersonInfo(1, "A Shah", "00000001", {"director", "chairman", "md"}, {"title": "Mr"}),
        PersonInfo(2, "B Rao", "00000002", {"independent_director"}, {"title": "Ms"}),
        PersonInfo(3, "C Iyer", None, {"independent_director"}, {}),
        PersonInfo(4, "D Jain", None, {"cfo"}, {}),
    ]
    b = gov.board_facts(people)
    assert b == {"directors": 3, "independent": 2, "chair": "executive", "women": 1}


def test_regulatory_links():
    people = [PersonInfo(1, "Mr. Ramesh Kumar Gupta", "01234567", {"director"}),
              PersonInfo(2, "Sunita Rao", None, {"independent_director"})]
    actions = [
        ActionRow(10, "SEBI", "order", "Order against Ramesh Kumar Gupta (DIN 01234567)", date(2025, 1, 1),
                  ["Ramesh Kumar Gupta"]),
        ActionRow(11, "SEBI", "order", "Order in the matter of XYZ Ltd", date(2025, 2, 1), ["Sunita Rao", "XYZ Ltd"]),
        ActionRow(12, "SEBI", "order", "Order", None, ["Suresh Kumar"]),
        ActionRow(13, "IBBI", "insolvency", "CIRP", None, [], person_id=2),
    ]
    links = {(lk["action_id"], lk["match_status"]) for lk in regulatory_links(people, actions)}
    assert links == {(10, "confirmed"), (11, "needs_review"), (13, "confirmed")}


def test_distressed_directorships():
    people = [PersonInfo(1, "A Shah", None, {"director"},
                         {"other_directorships": ["Sunrise Infra Projects Private Limited", "Good Co Ltd"]})]
    hits = distressed_directorships(people, ["SUNRISE INFRA PROJECTS PVT. LTD."], ["Old Mills Limited"])
    assert hits == [{"person": "A Shah", "din": None, "company": "Sunrise Infra Projects Private Limited",
                     "status": "insolvency"}]


def test_resignations_and_churn():
    as_of = date(2026, 12, 1)
    ev = [
        PeopleEvent(date(2024, 5, 1), ["cfo_change"], "Resignation of CFO"),
        PeopleEvent(date(2024, 5, 20), ["cfo_change"], "Appointment of CFO"),  # same change
        PeopleEvent(date(2025, 8, 1), ["cfo_change"], "Resignation of CFO"),
        PeopleEvent(date(2026, 3, 1), ["cs_change"], "Resignation of Company Secretary"),
        PeopleEvent(date(2026, 4, 1), ["independent_director_resignation", "director_resignation"],
                    "Resignation of Independent Director due to pre-occupation"),
        PeopleEvent(date(2026, 6, 1), ["auditor_resignation", "auditor_change"],
                    "Resignation of statutory auditor M/s ABC. The auditor resigned as the company did not provide "
                    "information and documents required for the audit."),
        PeopleEvent(date(2022, 1, 1), ["cfo_change"], "too old"),
    ]
    s = resignation_summary(ev, as_of)
    assert s["cfo_changes"] == 2 and s["cs_changes"] == 1
    assert len(s["independent_director_resignations"]) == 1
    assert s["auditor_resignations"][0]["with_concerns"] is True
    assert merge_changes([date(2026, 1, 1), date(2026, 1, 20), date(2026, 6, 1)]) == 2


def test_pay_vs_profit():
    pay = [{"name": "A", "amount_inr": 3e7, "is_promoter": True}, {"name": "B", "amount_inr": 1e7}]
    out = pay_vs_profit(pay, 1e9)
    assert out["kmp_pay_pct_pat"] == 4.0 and out["promoter_pay_pct_pat"] == 3.0
    assert pay_vs_profit(pay, -5e8)["note"] == "pay with a loss"


def test_pay_of_one_person_in_several_tables_counts_once():
    pay = [{"name": n, "amount_inr": a} for n, a in (
        ("P. Srinivas Reddy", 3.102e7), ("Mr. Parvat Srinivas Reddy", 3.102e7), ("Srinivas Reddy P", 31023400),
        ("A. Praveen Kumar Reddy", 9.91e6), ("Akepati Praveen Kumar Reddy", 9911400), ("Praveen Kumar Reddy", 0.99e6),
        ("Anushman Reddy", 1.486e7), ("A. Shah", 1e6), ("B. Shah", 2e6), ("C. Rao", None))]
    out = pay_vs_profit(pay, 1e9)
    assert out["people"] == 6
    assert out["kmp_pay_inr"] == pytest.approx(3.102e7 + 9.9114e6 + 1.486e7 + 3e6, rel=1e-3)


def test_cli_commands():
    from typer.testing import CliRunner

    from stockintel.analytics.management_cli import app

    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert all(cmd in result.output for cmd in ("run", "ledger", "tone"))
    assert CliRunner().invoke(app, ["run"]).exit_code != 0  # needs --isin or --pilot
