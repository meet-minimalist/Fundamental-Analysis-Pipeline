"""Every red-flag rule with hand-made rows; open / refresh / close of flags."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from stockintel.core import models as m
from stockintel.core.config import load_yaml
from stockintel.scoring import redflags

pytestmark = pytest.mark.db

AS_OF = date(2026, 12, 11)


def run(session, company, rule_id):
    return redflags.evaluate_company(session, company, AS_OF, {}, only=[rule_id])[rule_id]


def test_every_configured_rule_has_a_function():
    assert set(load_yaml("redflags")["rules"]) <= set(redflags.RULES)


# --------------------------------------------------------------------------- exclusion rules


def test_auditor_resigned_with_concerns(db_session, seed):
    c = seed.company(1)
    assert run(db_session, c, "auditor_resigned_with_concerns").status == "unknown"
    seed.announcement(c, "Resignation of Statutory Auditors", date(2026, 6, 1),
                      body="M/s ABC & Co, statutory auditors, have resigned citing non-cooperation by the management "
                           "and information not provided for the audit.")
    r = run(db_session, c, "auditor_resigned_with_concerns")
    assert r.status == "flag" and r.severity is None
    assert "non_cooperation" in r.evidence["values"]["concerns"]
    assert r.evidence["sources"][0]["url"].startswith("https://")


def test_auditor_resignation_without_reason_is_info(db_session, seed):
    c = seed.company(2)
    seed.announcement(c, "Resignation of Statutory Auditor of the Company", date(2026, 6, 1))
    r = run(db_session, c, "auditor_resigned_with_concerns")
    assert r.status == "flag" and r.severity == "info"
    c2 = seed.company(3)
    seed.announcement(c2, "Board meeting outcome", date(2026, 6, 1))
    assert run(db_session, c2, "auditor_resigned_with_concerns").status == "clear"


def test_credit_rating_default(db_session, seed):
    c = seed.company(4)
    assert run(db_session, c, "credit_rating_default").status == "unknown"
    seed.rating(c, "CARE BBB", date(2025, 5, 1), instrument="Term loan")
    assert run(db_session, c, "credit_rating_default").status == "clear"
    seed.rating(c, "CARE D", date(2026, 5, 1), action="downgraded", instrument="Term loan")
    r = run(db_session, c, "credit_rating_default")
    assert r.status == "flag" and r.evidence["values"]["ratings"] == ["CARE: CARE D"]


def test_sebi_fraud_order_confirmed_and_review(db_session, seed):
    c = seed.company(5)
    assert run(db_session, c, "sebi_fraud_order_promoter").status == "unknown"  # no SEBI data at all
    seed.regulatory(c, "SEBI", "order", "Final order in the matter of fraudulent trading (PFUTP) by promoters",
                    date(2025, 3, 1), match_status="needs_review")
    r = run(db_session, c, "sebi_fraud_order_promoter")
    assert r.status == "flag" and r.severity == "info"
    seed.regulatory(c, "SEBI", "order", "Order for market manipulation against the company", date(2026, 3, 1))
    r = run(db_session, c, "sebi_fraud_order_promoter")
    assert r.status == "flag" and r.severity is None


def test_going_concern_doubt(db_session, seed):
    c = seed.company(6)
    assert run(db_session, c, "going_concern_doubt").status == "unknown"
    seed.extracted(c, "audit", "opinion", {"basis": "standalone", "opinion_type": "unmodified"}, date(2026, 3, 31))
    assert run(db_session, c, "going_concern_doubt").status == "clear"
    seed.extracted(c, "audit", "going_concern", {"basis": "standalone", "summary": "Material uncertainty"},
                   date(2026, 3, 31), page=88)
    r = run(db_session, c, "going_concern_doubt")
    assert r.status == "flag" and r.evidence["sources"][0]["page"] == 88


def test_under_insolvency(db_session, seed):
    c = seed.company(7)
    other = seed.company(8)
    seed.surveillance(other, "ASM_LT")
    assert run(db_session, c, "under_insolvency").status == "clear"
    seed.surveillance(c, "IBC")
    assert run(db_session, c, "under_insolvency").status == "flag"


# --------------------------------------------------------------------------- warnings


def test_promoter_pledge_high_and_rising(db_session, seed):
    c = seed.company(9)
    assert run(db_session, c, "promoter_pledge_high").status == "unknown"
    seed.pledge(c, date(2026, 3, 31), 5.0)
    seed.pledge(c, date(2026, 6, 30), 18.0)
    assert run(db_session, c, "promoter_pledge_high").status == "clear"
    seed.pledge(c, date(2026, 9, 30), 31.5)
    r = run(db_session, c, "promoter_pledge_high")
    assert r.status == "flag" and r.evidence["values"]["pledged_pct_of_promoter"] == 31.5
    r = run(db_session, c, "promoter_pledge_rising")
    assert r.status == "flag" and len(r.evidence["values"]["series"]) == 3


def test_cfo_far_below_pat(db_session, seed):
    c = seed.company(10)
    assert run(db_session, c, "cfo_far_below_pat").status == "unknown"
    for y, pat, cfo in ((2024, 100, 20), (2025, 120, 30), (2026, 150, 40)):
        end = date(y, 3, 31)
        seed.fact(c, "revenue_from_operations", end, 1000 + y)
        seed.fact(c, "profit_after_tax", end, pat)
        seed.fact(c, "cash_from_operations", end, cfo, statement="cf")
    r = run(db_session, c, "cfo_far_below_pat")
    assert r.status == "flag" and len(r.evidence["values"]["years"]) == 3


def test_receivables_outgrow_sales(db_session, seed):
    c = seed.company(11)
    for y, rev, rec in ((2024, 1000, 100), (2025, 1050, 150), (2026, 1100, 220)):
        end = date(y, 3, 31)
        seed.fact(c, "revenue_from_operations", end, rev)
        seed.fact(c, "trade_receivables", end, rec, period_type="I", statement="bs")
    r = run(db_session, c, "receivables_outgrow_sales")
    assert r.status == "flag"
    assert r.evidence["values"]["window_years"] == 2
    assert r.evidence["values"]["receivable_growth_pct"] == pytest.approx(120.0)


def test_surveillance_entry(db_session, seed):
    c = seed.company(12)
    assert run(db_session, c, "surveillance_entry").status == "unknown"
    seed.surveillance(c, "GSM", stage="II")
    r = run(db_session, c, "surveillance_entry")
    assert r.status == "flag" and r.evidence["values"]["measures"][0]["measure"] == "GSM"


def test_late_filings(db_session, seed):
    c = seed.company(13)
    assert run(db_session, c, "late_filings").status == "unknown"
    for pe, due in ((date(2025, 12, 31), date(2026, 2, 14)), (date(2026, 6, 30), date(2026, 8, 14))):
        db_session.add(m.ExpectedEvent(company_id=c.id, event_type="results", period_end=pe, due_date=due,
                                       status="overdue"))
    # back-filled: received long after the due date, but the document was published on time -> not late
    doc = seed.document(c, "results", published_at=datetime(2025, 11, 10, tzinfo=UTC))
    db_session.add(m.ExpectedEvent(company_id=c.id, event_type="results", period_end=date(2025, 9, 30),
                                   due_date=date(2025, 11, 14), status="processed", document_id=doc.id,
                                   received_at=datetime(2026, 12, 10, tzinfo=UTC)))
    db_session.add(m.ExpectedEvent(company_id=c.id, event_type="transcript", period_end=date(2025, 9, 30),
                                   due_date=date(2025, 11, 21), status="overdue"))  # voluntary: ignored
    db_session.flush()
    r = run(db_session, c, "late_filings")
    assert r.status == "flag" and len(r.evidence["values"]["late"]) == 2


def test_independent_director_resignation(db_session, seed):
    c = seed.company(14)
    seed.announcement(c, "Resignation of Mr A as Non-Independent Director of the company", date(2026, 5, 1),
                      category="Resignation")
    assert run(db_session, c, "independent_director_resignation").status == "clear"
    seed.announcement(c, "Resignation of Ms B as Independent Director of the company w.e.f. today", date(2026, 7, 1),
                      category="Resignation")
    r = run(db_session, c, "independent_director_resignation")
    assert r.status == "flag" and r.evidence["values"]["announcements"] == 1


def test_cfo_or_cs_churn(db_session, seed):
    c = seed.company(15)
    seed.announcement(c, "Resignation of Mr C as Chief Financial Officer", date(2025, 1, 10), category="Resignation")
    assert run(db_session, c, "cfo_or_cs_churn").status == "clear"
    seed.announcement(c, "Resignation of Ms D as Company Secretary and Compliance Officer", date(2026, 2, 10),
                      category="Resignation")
    assert run(db_session, c, "cfo_or_cs_churn").status == "flag"


def test_rating_downgrade_and_inc(db_session, seed):
    c = seed.company(16)
    seed.rating(c, "CARE A", date(2026, 4, 1), action="reaffirmed", outlook="Stable")
    assert run(db_session, c, "rating_downgrade").status == "clear"
    assert run(db_session, c, "issuer_not_cooperating").status == "clear"
    seed.rating(c, "CARE BBB+", date(2026, 9, 1), action="downgraded", issuer_not_cooperating=True)
    assert run(db_session, c, "rating_downgrade").status == "flag"
    r = run(db_session, c, "issuer_not_cooperating")
    assert r.status == "flag" and r.evidence["values"]["agencies"] == ["CARE"]


def test_auditor_qualification(db_session, seed):
    c = seed.company(17)
    seed.extracted(c, "audit", "opinion", {"basis": "consolidated", "opinion_type": "qualified"}, date(2026, 3, 31))
    r = run(db_session, c, "auditor_qualification")
    assert r.status == "flag" and r.evidence["values"]["items"][0]["opinion_type"] == "qualified"


def test_caro_remarks_are_a_warning_only_when_serious(db_session, seed):
    d = date(2026, 3, 31)
    small, sub, fraud = seed.company(117), seed.company(118), seed.company(119)
    seed.extracted(small, "audit", "caro_adverse_remark", {"basis": "standalone", "caro_clause": "3(i)(c)"}, d)
    seed.extracted(sub, "audit", "caro_adverse_remark", {"basis": "consolidated", "caro_clause": "3(xi)(a)"}, d)
    seed.extracted(fraud, "audit", "caro_adverse_remark", {"basis": "standalone", "caro_clause": "3(xi)(a)"}, d)
    assert run(db_session, small, "auditor_qualification").severity == "info"
    assert run(db_session, sub, "auditor_qualification").severity == "info"
    r = run(db_session, fraud, "auditor_qualification")
    assert r.status == "flag" and r.severity is None and "serious CARO" in r.evidence["summary"]


def test_high_related_party_transactions(db_session, seed):
    c = seed.company(18)
    assert run(db_session, c, "high_related_party_transactions").status == "unknown"
    for q, rev in ((date(2026, 6, 30), 500), (date(2026, 9, 30), 500)):
        seed.fact(c, "revenue_from_operations", q, rev, period_type="Q")
    seed.fact(c, "raw:AmountOfRelatedPartyTransactionDuringTheReportingPeriod", date(2026, 9, 30), 150,
              period_type="Q", statement="other")
    r = run(db_session, c, "high_related_party_transactions")
    assert r.status == "flag" and r.evidence["values"]["pct_of_revenue"] == pytest.approx(15.0)
    # the filing also lists each transaction; they must not be added to the total again
    for name, amount in (("Promoter Co", 100), ("Fellow Subsidiary", 50)):
        seed.fact(c, "raw:AmountOfRelatedPartyTransactionDuringTheReportingPeriod", date(2026, 9, 30), amount,
                  period_type="Q", statement="other", dimension=name)
    r = run(db_session, c, "high_related_party_transactions")
    v = r.evidence["values"]
    assert v["pct_of_revenue"] == pytest.approx(15.0) and v["total_source"] == "reported total"
    assert v["largest"][0]["counterparty"] == "Promoter Co"



def test_related_party_leaves_out_own_subsidiaries(db_session, seed):
    from decimal import Decimal

    from stockintel.core import models as m

    c = seed.company(77)
    for q in (date(2026, 6, 30), date(2026, 9, 30)):
        seed.fact(c, "revenue_from_operations", q, 500, period_type="Q")
    rows = (("Total", "", None), ("Sub Inc", "Wholly Owned Subsidiary", 400), ("Promoter Co", "Promoter Group", 60),
            ("Sister Co", "Fellow Susbisidary", 40))
    for name, rel, amount in rows:
        value = 500 if amount is None else amount
        seed.s.add(m.FinancialFact(
            company_id=c.id, line_item="raw:AmountOfRelatedPartyTransactionDuringTheReportingPeriod",
            period_end=date(2026, 9, 30), period_type="Q", statement="other", basis="standalone",
            dimension="" if amount is None else name, value=Decimal(value),
            meta={"rpt_relationship": rel} if rel else {}))
    seed.s.flush()
    v = run(db_session, c, "high_related_party_transactions").evidence["values"]
    assert v["pct_of_revenue"] == pytest.approx(10.0)  # (60 + 40) / 1000
    assert v["total_source"].startswith("sum of transactions without")


def test_high_contingent_liabilities(db_session, seed):
    c = seed.company(19)
    assert run(db_session, c, "high_contingent_liabilities").status == "unknown"
    seed.fact(c, "total_equity", date(2026, 3, 31), 1000, period_type="I", statement="bs")
    seed.fact(c, "revenue_from_operations", date(2026, 3, 31), 5000)
    seed.extracted(c, "notes", "contingent_liabilities", {"amount_inr": 400.0}, date(2026, 3, 31))
    r = run(db_session, c, "high_contingent_liabilities")
    assert r.status == "flag" and r.evidence["values"]["pct_of_net_worth"] == pytest.approx(40.0)


def test_equity_dilution(db_session, seed):
    c = seed.company(20)
    seed.announcement(c, "Allotment of equity shares on preferential basis", date(2025, 3, 5),
                      category="Allotment of Securities")
    seed.announcement(c, "Outcome: allotment of equity shares on preferential basis", date(2025, 3, 6),
                      category="Allotment of Securities")
    assert run(db_session, c, "equity_dilution").status == "clear"  # same month = one issue
    seed.announcement(c, "Allotment of warrants convertible into equity shares", date(2026, 1, 20),
                      category="Allotment of Securities")
    r = run(db_session, c, "equity_dilution")
    assert r.status == "flag" and r.evidence["values"]["issue_months"] == ["2025-03", "2026-01"]


def test_other_income_and_beneish(db_session, seed):
    c = seed.company(21)
    assert run(db_session, c, "other_income_dependence").status == "unknown"
    seed.metric(c, "other_income_share_pbt", 45.0, unit="pct")
    seed.metric(c, "beneish_m", -1.2, period_end=date(2026, 3, 31), period_type="FY", unit="score")
    assert run(db_session, c, "other_income_dependence").status == "flag"
    assert run(db_session, c, "beneish_manipulator").status == "flag"
    c2 = seed.company(22)
    seed.metric(c2, "beneish_m", -2.5, period_end=date(2026, 3, 31), period_type="FY")
    assert run(db_session, c2, "beneish_manipulator").status == "clear"


def test_guidance_missed_repeatedly(db_session, seed):
    c = seed.company(23)
    assert run(db_session, c, "guidance_missed_repeatedly").status == "unknown"
    doc = seed.document(c, "transcript")
    for i, status in enumerate(["missed", "missed", "met", "missed"]):
        db_session.add(m.Guidance(company_id=c.id, made_in_document_id=doc.id, metric="revenue_growth",
                                  target_text=f"target {i}", quote=f"we expect growth {i}", status=status,
                                  due_period_end=date(2025, 3 + i, 28), resolved_on=date(2025, 6 + i, 1)))
    db_session.flush()
    r = run(db_session, c, "guidance_missed_repeatedly")
    assert r.status == "flag" and len(r.evidence["values"]["missed"]) == 3


def test_exchange_penalty_and_sebi_other(db_session, seed):
    c = seed.company(24)
    seed.regulatory(c, "NSE", "fine", "NSE fine for non-compliance with Reg 17", date(2026, 6, 30), amount=100000)
    r = run(db_session, c, "exchange_penalty")
    assert r.status == "flag" and r.evidence["values"]["total_amount_inr"] == 100000
    seed.regulatory(c, "SEBI", "order", "Adjudication order for delayed disclosure", date(2026, 2, 1))
    assert run(db_session, c, "sebi_order_other").status == "flag"
    assert run(db_session, c, "sebi_fraud_order_promoter").status == "clear"


# --------------------------------------------------------------------------- open / refresh / close


def test_open_refresh_close(db_session, seed):
    c = seed.company(30)
    seed.pledge(c, date(2026, 9, 30), 40.0)
    res = redflags.evaluate_company(db_session, c, AS_OF)
    acts = redflags.apply_results(db_session, c, res)
    assert "promoter_pledge_high" in acts["opened"]
    flag = db_session.execute(select(m.Flag).where(m.Flag.company_id == c.id,
                                                   m.Flag.rule_id == "promoter_pledge_high")).scalar_one()
    assert flag.status == "open" and flag.severity == "warning" and flag.evidence["values"]["threshold"] == 25

    acts = redflags.apply_results(db_session, c, redflags.evaluate_company(db_session, c, AS_OF))
    assert "promoter_pledge_high" in acts["refreshed"]
    assert db_session.execute(select(m.Flag).where(m.Flag.company_id == c.id,
                                                   m.Flag.rule_id == "promoter_pledge_high")).scalars().all() == [flag]

    seed.pledge(c, date(2026, 12, 1), 0.0)
    acts = redflags.apply_results(db_session, c, redflags.evaluate_company(db_session, c, AS_OF))
    assert "promoter_pledge_high" in acts["closed"]
    db_session.refresh(flag)
    assert flag.status == "closed"


def test_flag_closes_when_data_disappears(db_session, seed):
    c = seed.company(32)
    seed.surveillance(c, "GSM")
    redflags.apply_results(db_session, c, redflags.evaluate_company(db_session, c, AS_OF))
    db_session.execute(m.SurveillanceStatus.__table__.delete().where(m.SurveillanceStatus.company_id == c.id))
    res = redflags.evaluate_company(db_session, c, AS_OF)
    assert res["surveillance_entry"].status == "unknown"
    acts = redflags.apply_results(db_session, c, res)
    assert "surveillance_entry" in acts["closed"]
    f = db_session.execute(select(m.Flag).where(m.Flag.company_id == c.id,
                                                m.Flag.rule_id == "surveillance_entry")).scalar_one()
    assert f.status == "closed" and f.evidence["closed_reason"].startswith("data no longer supports")


def test_rule_error_keeps_flag_open(db_session, seed, monkeypatch):
    c = seed.company(33)
    seed.surveillance(c, "GSM")
    redflags.apply_results(db_session, c, redflags.evaluate_company(db_session, c, AS_OF))

    def boom(ctx):
        raise RuntimeError("broken")

    monkeypatch.setitem(redflags.RULES, "surveillance_entry", boom)
    acts = redflags.apply_results(db_session, c, redflags.evaluate_company(db_session, c, AS_OF))
    assert "surveillance_entry" not in acts["closed"]


def test_run_flags_summary(db_session, seed):
    c = seed.company(31)
    seed.surveillance(c, "ESM")
    summary = redflags.run_flags(db_session, [c], AS_OF)
    assert summary["companies"] == 1 and summary["opened"] >= 1
    assert any(x.startswith("surveillance_entry") for x in summary["flags"][c.isin])
