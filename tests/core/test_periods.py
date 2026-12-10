from datetime import date

import pytest

from stockintel.core import periods as p


def test_fiscal_year_and_quarter_april_march():
    assert p.fiscal_year(date(2024, 4, 1)) == 2025
    assert p.fiscal_year(date(2025, 3, 31)) == 2025
    assert p.fiscal_quarter(date(2024, 4, 15)) == 1
    assert p.fiscal_quarter(date(2024, 9, 30)) == 2
    assert p.fiscal_quarter(date(2024, 12, 31)) == 3
    assert p.fiscal_quarter(date(2025, 2, 1)) == 4


def test_quarter_end():
    assert p.quarter_end(2025, 1) == date(2024, 6, 30)
    assert p.quarter_end(2025, 3) == date(2024, 12, 31)
    assert p.quarter_end(2025, 4) == date(2025, 3, 31)
    # December year-end company (US style)
    assert p.quarter_end(2025, 4, fy_end_month=12) == date(2025, 12, 31)
    assert p.quarter_end(2025, 1, fy_end_month=12) == date(2025, 3, 31)


def test_labels_round_trip():
    assert p.period_label(date(2024, 12, 31), "Q") == "FY25Q3"
    assert p.period_label(date(2025, 3, 31), "FY") == "FY25"
    assert p.period_label(date(2024, 9, 30), "H") == "FY25H1"
    assert p.parse_period_label("FY25Q3") == (date(2024, 12, 31), "Q")
    assert p.parse_period_label("FY2025") == (date(2025, 3, 31), "FY")
    with pytest.raises(ValueError):
        p.parse_period_label("2025Q1")


def test_quarter_ends_between_and_previous():
    assert p.quarter_ends_between(date(2024, 5, 1), date(2025, 1, 1)) == [
        date(2024, 6, 30), date(2024, 9, 30), date(2024, 12, 31)
    ]
    assert p.previous_quarter_end(date(2024, 7, 10)) == date(2024, 6, 30)
    assert p.previous_quarter_end(date(2024, 6, 30)) == date(2024, 3, 31)


def test_working_days_skip_weekends_and_holidays():
    friday = date(2026, 12, 4)
    assert p.add_working_days(friday, 1) == date(2026, 12, 7)
    assert p.add_working_days(friday, 1, {date(2026, 12, 7)}) == date(2026, 12, 8)
    assert p.add_working_days(date(2026, 12, 7), -1) == friday


def test_add_months_clamps_day():
    assert p.add_months(date(2025, 3, 31), 6) == date(2025, 9, 30)
