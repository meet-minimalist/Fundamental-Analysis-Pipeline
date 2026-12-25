"""Share splits and bonus issues, found from the price step at the open of the ex-date.

Stored prices are the traded prices. For a chart, a 52-week high or a price change, older prices must be
divided by the split factor. Valuation history does not use this: it uses the share count of each quarter.
A step below 1.4 times is not changed (it can be a market fall), so a small bonus issue (1:4) stays in the data.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date

MIN_STEP = 1.4
TOLERANCE = 0.13  # the open of the ex-date also has the normal move of that day
RATIOS = (1.5, 5 / 3, 2, 2.5, 3, 4, 5, 6, 8, 10, 11, 15, 20, 25, 50, 100)


def split_ratio(prev_close: float | None, open_: float | None) -> float | None:
    """2.0 for a 1:2 split or a 1:1 bonus issue; None when the step is not a split."""
    if not prev_close or not open_ or prev_close / open_ < MIN_STEP:
        return None
    step = prev_close / open_
    best = min(RATIOS, key=lambda r: abs(math.log(step / r)))
    return best if abs(step / best - 1) <= TOLERANCE else None


def price_divisors(rows: Sequence[tuple[date, float | None, float | None]]) -> dict[date, float]:
    """``rows``: (trade date, open, close), oldest first. {trade date: divisor for the prices of that day}."""
    out: dict[date, float] = {}
    divisor = 1.0
    for i in range(len(rows) - 1, -1, -1):
        d, open_, close = rows[i]
        out[d] = divisor
        if i:
            ratio = split_ratio(rows[i - 1][2], open_ or close)
            if ratio:
                divisor *= ratio
    return out
