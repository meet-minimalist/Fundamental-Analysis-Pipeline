"""Indian fiscal-period helpers.

Indian companies mostly use an April-March fiscal year. FY2025 = 1 Apr 2024 .. 31 Mar 2025.
Quarters: Q1 = Apr-Jun, Q2 = Jul-Sep, Q3 = Oct-Dec, Q4 = Jan-Mar.
All functions accept ``fy_end_month`` for companies with another year end (and for US later).
"""

from __future__ import annotations

import calendar as _cal
import re
from datetime import date, timedelta


def month_end(year: int, month: int) -> date:
    return date(year, month, _cal.monthrange(year, month)[1])


def fiscal_year(d: date, fy_end_month: int = 3) -> int:
    """Fiscal year label (the calendar year in which the fiscal year ends)."""
    return d.year if d.month <= fy_end_month else d.year + 1


def fiscal_quarter(d: date, fy_end_month: int = 3) -> int:
    """Fiscal quarter number 1-4 of a date."""
    months_since_start = (d.month - fy_end_month - 1) % 12
    return months_since_start // 3 + 1


def quarter_end(fy: int, quarter: int, fy_end_month: int = 3) -> date:
    """Last day of fiscal quarter ``quarter`` (1-4) of fiscal year ``fy``."""
    if not 1 <= quarter <= 4:
        raise ValueError("quarter must be 1-4")
    end_month_index = (fy_end_month - 1 - 3 * (4 - quarter)) % 12 + 1
    year = fy if end_month_index <= fy_end_month else fy - 1
    return month_end(year, end_month_index)


def fiscal_year_end(fy: int, fy_end_month: int = 3) -> date:
    return month_end(fy, fy_end_month)


def quarter_ends_between(start: date, end: date, fy_end_month: int = 3) -> list[date]:
    """All fiscal quarter-end dates d with start <= d <= end, ascending."""
    out: list[date] = []
    fy = fiscal_year(start, fy_end_month)
    while True:
        for q in range(1, 5):
            qe = quarter_end(fy, q, fy_end_month)
            if qe > end:
                return out
            if qe >= start:
                out.append(qe)
        fy += 1


def previous_quarter_end(d: date, fy_end_month: int = 3) -> date:
    """The latest quarter-end strictly before ``d``."""
    fy, q = fiscal_year(d, fy_end_month), fiscal_quarter(d, fy_end_month)
    qe = quarter_end(fy, q, fy_end_month)
    if qe < d:
        return qe
    return quarter_end(fy, q - 1, fy_end_month) if q > 1 else quarter_end(fy - 1, 4, fy_end_month)


def period_label(period_end: date, period_type: str = "Q", fy_end_month: int = 3) -> str:
    """Human label: ``FY25Q3`` for a quarter, ``FY25H1`` for a half, ``FY25`` for a year."""
    fy = fiscal_year(period_end, fy_end_month) % 100
    q = fiscal_quarter(period_end, fy_end_month)
    if period_type == "Q":
        return f"FY{fy:02d}Q{q}"
    if period_type == "H":
        return f"FY{fy:02d}H{1 if q <= 2 else 2}"
    if period_type == "9M":
        return f"FY{fy:02d}9M"
    return f"FY{fy:02d}"


_LABEL_RE = re.compile(r"^FY(\d{2,4})(?:(Q)([1-4])|(H)([12])|(9M))?$")


def parse_period_label(label: str, fy_end_month: int = 3) -> tuple[date, str]:
    """Inverse of ``period_label``: returns (period_end, period_type)."""
    m = _LABEL_RE.match(label.strip().upper())
    if not m:
        raise ValueError(f"Bad period label: {label!r}")
    fy = int(m.group(1))
    fy = fy + 2000 if fy < 100 else fy
    if m.group(2):
        return quarter_end(fy, int(m.group(3)), fy_end_month), "Q"
    if m.group(4):
        return quarter_end(fy, 2 if m.group(5) == "1" else 4, fy_end_month), "H"
    if m.group(6):
        return quarter_end(fy, 3, fy_end_month), "9M"
    return fiscal_year_end(fy, fy_end_month), "FY"


def add_working_days(d: date, days: int, holidays: set[date] | None = None) -> date:
    """Add (or subtract, if negative) working days, skipping weekends and ``holidays``."""
    holidays = holidays or set()
    step = 1 if days >= 0 else -1
    remaining = abs(days)
    cur = d
    while remaining:
        cur += timedelta(days=step)
        if cur.weekday() < 5 and cur not in holidays:
            remaining -= 1
    return cur


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, _cal.monthrange(year, month)[1]))
