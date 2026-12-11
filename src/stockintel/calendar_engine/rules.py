"""Statutory filing deadlines (SEBI LODR) from ``config/calendar.yaml``.

All functions are pure: they take dates and return dates. Working days skip Saturdays,
Sundays and the exchange holidays listed in ``calendar.yaml``.

Rules (confirm against the current LODR before production use):

* results           Q1-Q3: 45 days after quarter end; Q4 / annual: 60 days (Reg 33)
* board notice      at least 2 working days before the board meeting (Reg 29)
* shareholding      21 days after quarter end (Reg 31)
* governance        30 days after quarter end (Reg 27(2))
* transcript        5 working days after the earnings call (Reg 46)
* annual report     21 days before the AGM; AGM within 6 months of the year end (Reg 34)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from stockintel.core.config import load_yaml
from stockintel.core.contracts import EventType
from stockintel.core.periods import add_months, add_working_days, fiscal_quarter, month_end

# Event types that the engine creates for each quarter, and once a year.
QUARTERLY_EVENTS = (EventType.RESULTS.value, EventType.SHAREHOLDING.value, EventType.GOVERNANCE.value,
                    EventType.TRANSCRIPT.value)
ANNUAL_EVENTS = (EventType.ANNUAL_REPORT.value,)


@dataclass(frozen=True)
class ExpectedSpec:
    """One expected filing (before it is written to ``expected_event``)."""

    event_type: str
    period_end: date
    due_date: date
    notes: str | None = None


@dataclass
class CalendarRules:
    raw: dict[str, Any] = field(default_factory=dict)
    holidays: frozenset[date] = frozenset()

    @classmethod
    def load(cls, data: dict[str, Any] | None = None) -> CalendarRules:
        data = data if data is not None else load_yaml("calendar")
        hol = set()
        for h in data.get("holidays") or []:
            hol.add(h if isinstance(h, date) else date.fromisoformat(str(h)))
        return cls(raw=data.get("rules") or {}, holidays=frozenset(hol))

    # ------------------------------------------------------------------ helpers

    def _rule(self, name: str, key: str, default: int) -> int:
        return int((self.raw.get(name) or {}).get(key, default))

    def is_working_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def add_working_days(self, d: date, days: int) -> date:
        return add_working_days(d, days, set(self.holidays))

    # ------------------------------------------------------------------ deadlines

    def results_due(self, period_end: date, fy_end_month: int = 3) -> date:
        """45 days after Q1-Q3; 60 days after Q4 (audited annual results)."""
        q = fiscal_quarter(period_end, fy_end_month)
        annual_quarters = (self.raw.get("annual_results") or {}).get("quarters", [4])
        if q in annual_quarters:
            days = self._rule("annual_results", "days_after_period_end", 60)
        else:
            days = self._rule("quarterly_results", "days_after_period_end", 45)
        return period_end + timedelta(days=days)

    def board_notice_due(self, meeting_date: date) -> date:
        """Last day for the prior intimation of a results board meeting."""
        return self.add_working_days(meeting_date, -self._rule("board_meeting_notice", "working_days_before_meeting", 2))

    def shareholding_due(self, period_end: date) -> date:
        return period_end + timedelta(days=self._rule("shareholding_pattern", "days_after_period_end", 21))

    def governance_due(self, period_end: date) -> date:
        return period_end + timedelta(days=self._rule("governance_report", "days_after_period_end", 30))

    def transcript_due(self, call_date: date) -> date:
        return self.add_working_days(call_date, self._rule("concall_transcript", "working_days_after_call", 5))

    def concall_audio_due(self, call_date: date) -> date:
        hours = self._rule("concall_audio", "hours_after_call", 24)
        return call_date + timedelta(days=max(1, -(-hours // 24)))

    def agm_deadline(self, fy_end: date) -> date:
        months = self._rule("annual_report", "agm_months_after_fy_end", 6)
        d = add_months(fy_end, months)
        return month_end(d.year, d.month)

    def annual_report_due(self, fy_end: date, agm_date: date | None = None) -> date:
        """Annual report must reach shareholders 21 days before the AGM (latest AGM date if unknown)."""
        agm = agm_date or self.agm_deadline(fy_end)
        return agm - timedelta(days=self._rule("annual_report", "dispatch_days_before_agm", 21))

    def transcript_due_without_call(self, period_end: date, fy_end_month: int = 3) -> date:
        """Estimate when the call date is unknown: call on the results deadline, then 5 working days."""
        return self.transcript_due(self.results_due(period_end, fy_end_month))

    # ------------------------------------------------------------------ expected events

    def expected_for_quarter(self, period_end: date, fy_end_month: int = 3,
                             event_types: tuple[str, ...] = QUARTERLY_EVENTS,
                             include_annual: bool = True) -> list[ExpectedSpec]:
        out: list[ExpectedSpec] = []
        for et in event_types:
            if et == EventType.RESULTS.value:
                out.append(ExpectedSpec(et, period_end, self.results_due(period_end, fy_end_month)))
            elif et == EventType.SHAREHOLDING.value:
                out.append(ExpectedSpec(et, period_end, self.shareholding_due(period_end)))
            elif et == EventType.GOVERNANCE.value:
                out.append(ExpectedSpec(et, period_end, self.governance_due(period_end)))
            elif et == EventType.TRANSCRIPT.value:
                out.append(ExpectedSpec(et, period_end, self.transcript_due_without_call(period_end, fy_end_month),
                                        "due date estimated: call date not known yet"))
        if include_annual and fiscal_quarter(period_end, fy_end_month) == 4:
            out.append(ExpectedSpec(EventType.ANNUAL_REPORT.value, period_end, self.annual_report_due(period_end),
                                    "due date from the latest AGM date; AGM date not known yet"))
        return out


def get_rules() -> CalendarRules:
    return CalendarRules.load()
