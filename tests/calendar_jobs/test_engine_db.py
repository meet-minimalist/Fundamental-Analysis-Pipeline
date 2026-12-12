"""Calendar engine status transitions on the test database (ISINs INE0CALJ...)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from stockintel.calendar_engine import engine
from stockintel.core import models as m
from stockintel.core.contracts import EventCalendarRecord

pytestmark = pytest.mark.db

TODAY = date(2026, 12, 11)
ISIN = "INE0CALJ0001"
OTHER = "INE0CALJ0002"  # tier A, not a target


def _company(s, isin: str, tier: str = "C", pilot: bool = True, symbol: str = "CALJONE") -> m.Company:
    c = m.Company(isin=isin, name=f"Calendar Test {isin}", tier=tier, in_pilot=pilot, primary_symbol=symbol,
                  fy_end_month=3)
    s.add(c)
    s.flush()
    s.add(m.Listing(company_id=c.id, exchange="NSE", symbol=symbol))
    s.flush()
    return c


def _ann(s, c: m.Company, ref: str, when: datetime, subject: str, ctype: str = "other", tags=None) -> m.Announcement:
    a = m.Announcement(company_id=c.id, exchange="NSE", exchange_ref=f"CALJ-{ref}", symbol=c.primary_symbol,
                       isin=c.isin, subject=subject, announced_at=when, classified_type=ctype,
                       classified_tags=tags or [])
    s.add(a)
    s.flush()
    return a


def _ev(s, c: m.Company, et: str, pe: date) -> m.ExpectedEvent:
    return s.execute(select(m.ExpectedEvent).where(m.ExpectedEvent.company_id == c.id, m.ExpectedEvent.event_type == et,
                                                   m.ExpectedEvent.period_end == pe)).scalar_one()


def _dt(y, mo, d, h=10) -> datetime:
    return datetime(y, mo, d, h, tzinfo=UTC)


def test_build_creates_rows_for_targets_only(db_session):
    s = db_session
    c = _company(s, ISIN)
    _company(s, OTHER, tier="A", pilot=False, symbol="CALJTWO")
    out = engine.build(s, today=TODAY, isins=[ISIN, OTHER], history_years=1)
    # explicit isins: both; 6 quarters x 4 events + 2 annual reports each
    assert out == {"companies": 2, "events": 52}
    rows = s.execute(select(m.ExpectedEvent).where(m.ExpectedEvent.company_id == c.id)).scalars().all()
    assert len(rows) == 26 and {r.status for r in rows} == {"expected"}
    assert _ev(s, c, "results", date(2026, 3, 31)).due_date == date(2026, 5, 30)
    assert _ev(s, c, "results", date(2026, 9, 30)).due_date == date(2026, 11, 14)
    # default selection = deep tier / pilot / watchlist only
    assert [t.isin for t in engine.target_companies(s, None) if t.isin.startswith("INE0CALJ")] == [ISIN]


def test_status_transitions(db_session):
    s = db_session
    c = _company(s, ISIN)
    engine.build(s, today=TODAY, isins=[ISIN], history_years=1)

    # announcements cover the filing windows of Q2 FY27 (first one before the quarter end)
    _ann(s, c, "early", _dt(2026, 9, 1), "Disclosure under Regulation 30")
    # results filed on time -> received
    _ann(s, c, "res", _dt(2026, 11, 10), "Financial results for the quarter ended September 30, 2026", "results")
    # earnings-call schedule -> transcript announced; due 5 working days after the call
    _ann(s, c, "call", _dt(2026, 11, 10), "Schedule of earnings conference call on November 12, 2026",
         tags=["analyst_meet"])
    # shareholding is collected for this company from Q1 on: a missing Q2 pattern is visible
    s.add(m.Shareholding(company_id=c.id, period_end=date(2026, 6, 30), category="promoter", pct=50.0))
    # board meeting for Q3 results (exchange calendar) -> results announced
    rec = EventCalendarRecord(exchange="NSE", symbol="CALJONE", isin=None, event_type="results",
                              event_date=date(2027, 1, 28), purpose="Financial Results", period_end=date(2026, 12, 31))
    out = engine.refresh(s, today=TODAY, isins=[ISIN], calendar_records=[rec], history_years=1)
    assert out["event_calendar"]["updated"] == 1

    q2 = date(2026, 9, 30)
    res = _ev(s, c, "results", q2)
    assert res.status == "received" and res.received_at is not None
    tr = _ev(s, c, "transcript", q2)
    assert tr.scheduled_date == date(2026, 11, 12) and tr.due_date == date(2026, 11, 19)
    assert tr.status == "overdue"  # no transcript by 19 Nov
    assert _ev(s, c, "shareholding", q2).status == "overdue"
    assert _ev(s, c, "shareholding", date(2026, 6, 30)).status == "processed"
    # governance filings are not collected for this company: never reported as late
    assert _ev(s, c, "governance", q2).status == "expected"
    q3 = _ev(s, c, "results", date(2026, 12, 31))
    assert q3.status == "announced" and q3.scheduled_date == date(2027, 1, 28)
    # history before the first announcement is not reported as late
    old = _ev(s, c, "results", date(2026, 3, 31))
    assert old.status == "expected" and out["overdue"]["unknown_history"] > 0

    # the transcript arrives late -> received with a note; XBRL numbers -> results processed
    _ann(s, c, "tr", _dt(2026, 12, 1), "Transcript of the earnings call", "transcript", ["earnings_call"])
    s.add(m.FinancialFact(company_id=c.id, period_end=q2, period_type="Q", basis="standalone", statement="pl",
                          line_item="revenue", value=Decimal("100")))
    s.flush()
    engine.refresh(s, today=TODAY, isins=[ISIN], history_years=1)
    tr = _ev(s, c, "transcript", q2)
    assert tr.status == "received" and "filed late by 12 days" in tr.notes
    assert _ev(s, c, "results", q2).status == "processed"

    # idempotent: a second refresh changes nothing, and build never resets a status
    before = {(e.event_type, e.period_end): e.status for e in s.execute(
        select(m.ExpectedEvent).where(m.ExpectedEvent.company_id == c.id)).scalars()}
    engine.refresh(s, today=TODAY, isins=[ISIN], history_years=1)
    after = {(e.event_type, e.period_end): e.status for e in s.execute(
        select(m.ExpectedEvent).where(m.ExpectedEvent.company_id == c.id)).scalars()}
    assert before == after


def test_documents_mark_received_and_processed(db_session):
    s = db_session
    c = _company(s, ISIN)
    engine.build(s, today=TODAY, isins=[ISIN], history_years=1)
    s.add(m.Document(company_id=c.id, doc_type="annual_report", source="nse", sha256="c" * 64,
                     period_end=date(2026, 3, 31), parse_status="parsed",
                     published_at=_dt(2026, 8, 20)))
    s.add(m.Document(company_id=c.id, doc_type="transcript", source="nse", sha256="d" * 64,
                     period_end=date(2026, 6, 30), parse_status="pending", published_at=_dt(2026, 8, 20)))
    s.add(m.Shareholding(company_id=c.id, period_end=date(2026, 6, 30), category="promoter", pct=55.0))
    s.flush()
    out = engine.apply_documents(s, [ISIN])
    assert out["processed"] == 2 and out["received"] == 1
    assert _ev(s, c, "annual_report", date(2026, 3, 31)).status == "processed"
    assert _ev(s, c, "transcript", date(2026, 6, 30)).status == "received"
    assert _ev(s, c, "shareholding", date(2026, 6, 30)).status == "processed"


def test_agm_sets_annual_report_due(db_session):
    s = db_session
    c = _company(s, ISIN)
    engine.build(s, today=date(2026, 6, 1), isins=[ISIN], history_years=1)
    rec = EventCalendarRecord(exchange="NSE", symbol="CALJONE", event_type="agm", event_date=date(2026, 8, 28))
    engine.apply_event_calendar(s, [rec], isins=[ISIN])
    ev = _ev(s, c, "annual_report", date(2026, 3, 31))
    assert ev.status == "announced" and ev.due_date == date(2026, 8, 7) and ev.scheduled_date == date(2026, 8, 28)
    # a later build keeps the actual due date
    engine.build(s, today=date(2026, 6, 2), isins=[ISIN], history_years=1)
    s.refresh(ev)
    assert ev.due_date == date(2026, 8, 7)


@pytest.mark.db
def test_pending_llm_documents_ignores_non_llm_facts(db_session):
    from stockintel.jobs.flows import pending_llm_documents

    c = _company(db_session, "INE0LLMP0001", symbol="LLMPEND")
    doc = m.Document(company_id=c.id, doc_type="annual_report", source="nse", sha256="llmpend" + "0" * 57,
                     parse_status="parsed")
    db_session.add(doc)
    db_session.flush()

    def fact(model: str) -> None:
        db_session.add(m.ExtractedFact(company_id=c.id, document_id=doc.id, module="people", key="din",
                                       model=model, prompt_version="v1"))
        db_session.flush()

    def waiting() -> bool:
        return any(d["document_id"] == doc.id for d in pending_llm_documents(10000, session=db_session))

    assert waiting()
    fact("din-scan-v1")  # a text scan is not LLM extraction
    fact("finbert:ProsusAI/finbert")
    assert waiting()
    fact("qwen3:4b")
    assert not waiting()
