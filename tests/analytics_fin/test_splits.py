from datetime import date

import pytest

from stockintel.analytics.splits import price_divisors, split_ratio


@pytest.mark.parametrize(("prev_close", "open_", "ratio"), [
    (1534.8, 775.0, 2), (2343.3, 123.0, 20), (605.15, 160.0, 4), (729.55, 247.55, 3), (3999.9, 404.15, 10),
    (1724.55, 1379.65, None), (95.45, 78.95, None), (100, None, None)])
def test_split_ratio_real_cases(prev_close, open_, ratio):
    assert split_ratio(prev_close, open_) == ratio


def test_divisors_multiply_over_two_splits():
    d = [date(2026, 1, i) for i in range(1, 6)]
    rows = [(d[0], 1000, 1000), (d[1], 500, 500), (d[2], 500, 510), (d[3], 102, 100), (d[4], 100, 101)]
    assert price_divisors(rows) == {d[0]: 10, d[1]: 5, d[2]: 5, d[3]: 1, d[4]: 1}
