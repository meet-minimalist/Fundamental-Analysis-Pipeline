"""Statutory deadline rules (offline)."""

from __future__ import annotations

from datetime import date

from stockintel.calendar_engine.engine import (
    announcement_period,
    dates_in_text,
    event_date_from_text,
    normalize_quarter_end,
    periods_for,
    previous_fy_end,
)
from stockintel.calendar_engine.rules import CalendarRules

RULES = CalendarRules.load({
    "rules": {
        "quarterly_results": {"days_after_period_end": 45, "quarters": [1, 2, 3]},
        "annual_results": {"days_after_period_end": 60, "quarters": [4]},
        "board_meeting_notice": {"working_days_before_meeting": 2},
        "shareholding_pattern": {"days_after_period_end": 21},
        "governance_report": {"days_after_period_end": 30},
        "concall_transcript": {"working_days_after_call": 5},
        "annual_report": {"agm_months_after_fy_end": 6, "dispatch_days_before_agm": 21},
    },
    "holidays": ["2026-11-09"],
})


def test_results_45_days_for_q1_to_q3():
    assert RULES.results_due(date(2026, 6, 30)) == date(2026, 8, 14)
    assert RULES.results_due(date(2026, 9, 30)) == date(2026, 11, 14)
    assert RULES.results_due(date(2026, 12, 31)) == date(2027, 2, 14)


def test_q4_results_60_days():
    assert RULES.results_due(date(2026, 3, 31)) == date(2026, 5, 30)


def test_q4_follows_company_year_end():
    # December year end: Q4 ends 31 Dec -> 60 days; 31 Mar is Q1 -> 45 days
    assert RULES.results_due(date(2026, 12, 31), fy_end_month=12) == date(2027, 3, 1)
    assert RULES.results_due(date(2026, 3, 31), fy_end_month=12) == date(2026, 5, 15)


def test_working_days_skip_weekend_and_holiday():
    # call on Thu 5 Nov 2026: Fri 6, (Sat, Sun), (Mon 9 = holiday), Tue 10, Wed 11, Thu 12, Fri 13
    assert RULES.transcript_due(date(2026, 11, 5)) == date(2026, 11, 13)
    # call on Fri: Mon .. Fri of next week
    assert RULES.transcript_due(date(2026, 10, 30)) == date(2026, 11, 6)
    assert not RULES.is_working_day(date(2026, 11, 9))


def test_board_notice_two_working_days_before():
    # meeting on Tue 10 Nov 2026; Mon 9 is a holiday -> Fri 6, Thu 5
    assert RULES.board_notice_due(date(2026, 11, 10)) == date(2026, 11, 5)


def test_shareholding_governance_and_annual_report():
    pe = date(2026, 9, 30)
    assert RULES.shareholding_due(pe) == date(2026, 10, 21)
    assert RULES.governance_due(pe) == date(2026, 10, 30)
    assert RULES.agm_deadline(date(2026, 3, 31)) == date(2026, 9, 30)
    assert RULES.annual_report_due(date(2026, 3, 31)) == date(2026, 9, 9)
    assert RULES.annual_report_due(date(2026, 3, 31), agm_date=date(2026, 8, 28)) == date(2026, 8, 7)


def test_expected_for_quarter_adds_annual_report_in_q4():
    q2 = {s.event_type for s in RULES.expected_for_quarter(date(2026, 9, 30))}
    q4 = {s.event_type for s in RULES.expected_for_quarter(date(2027, 3, 31))}
    assert q2 == {"results", "shareholding", "governance", "transcript"}
    assert q4 == q2 | {"annual_report"}
    tr = next(s for s in RULES.expected_for_quarter(date(2026, 9, 30)) if s.event_type == "transcript")
    assert tr.due_date == RULES.transcript_due(date(2026, 11, 14)) and "estimated" in tr.notes


def test_default_config_loads():
    rules = CalendarRules.load()
    assert rules.results_due(date(2026, 3, 31)) == date(2026, 5, 30)


def test_periods_cover_history_and_next_quarter():
    ps = periods_for(date(2026, 12, 11), 3, history_years=1)
    assert ps[0] == date(2025, 12, 31) and ps[-1] == date(2027, 3, 31)
    assert date(2026, 12, 31) in ps and len(ps) == 6


def test_period_helpers():
    assert normalize_quarter_end(date(2026, 9, 30)) == date(2026, 9, 30)
    assert normalize_quarter_end(date(2026, 8, 31)) is None
    assert previous_fy_end(date(2026, 8, 1)) == date(2026, 3, 31)
    assert previous_fy_end(date(2026, 3, 31)) == date(2025, 3, 31)
    assert announcement_period("results", "results for the quarter ended September 30, 2026", date(2026, 11, 2)) \
        == date(2026, 9, 30)
    assert announcement_period("transcript", "Transcript of the earnings call", date(2026, 11, 20)) == date(2026, 9, 30)
    assert announcement_period("annual_report", "Annual Report 2025-26", date(2026, 8, 10)) == date(2026, 3, 31)


def test_dates_in_text():
    txt = "Board meeting on Monday, November 10, 2026 and call on 12th Nov 2026 at 4 PM; ref 13-11-2026"
    assert dates_in_text(txt) == [date(2026, 11, 10), date(2026, 11, 12), date(2026, 11, 13)]
    assert event_date_from_text(txt, date(2026, 11, 11)) == date(2026, 11, 12)
    assert event_date_from_text("nothing here", date(2026, 11, 11)) is None
