"""Ownership metrics from shareholding patterns and pledge snapshots (percentage points).

* ``promoter_holding``              latest promoter %
* ``promoter_holding_change_4q``    promoter % now - 4 quarters (12 months) earlier
* ``fii_change_4q``, ``dii_change_4q``, ``mf_change_4q``
* ``institutional_change_4q``       (fii + dii) now - 12 months earlier
* ``pledge_pct``                    pledged % of promoter shares (latest)
* ``pledge_pct_of_total``           pledged % of all shares
* ``pledge_rising_quarters``        number of consecutive latest quarters with a pledge increase

All values use period type ``Q`` and basis ``standalone`` (ownership has no basis).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import date

from stockintel.analytics.timeseries import metric
from stockintel.core.contracts import MetricRecord, PledgeRecord, ShareholdingRecord
from stockintel.core.periods import add_months

BASIS = "standalone"


def compute_ownership(
    isin: str, holdings: Iterable[ShareholdingRecord], pledges: Iterable[PledgeRecord] = ()
) -> list[MetricRecord]:
    by_date: dict[date, dict[str, float | None]] = defaultdict(dict)
    for h in holdings:
        by_date[h.period_end][h.category] = h.pct
    pledge_by_date = {p.as_of: p for p in pledges}
    for h in holdings:  # promoter row pledged_pct when there is no pledge snapshot
        if h.category == "promoter" and h.period_end not in pledge_by_date and h.pledged_pct is not None:
            pledge_by_date[h.period_end] = PledgeRecord(isin=isin, as_of=h.period_end, pledged_pct_of_promoter=h.pledged_pct)
    if not by_date:
        return []
    latest = max(by_date)
    year_ago = add_months(latest, -12)
    out = [metric(isin, "promoter_holding", by_date[latest].get("promoter"), latest, "Q", BASIS, "pct")]

    def change(cat: str | tuple[str, ...]) -> tuple[float | None, str | None]:
        cats = (cat,) if isinstance(cat, str) else cat
        if year_ago not in by_date:
            return None, f"no shareholding for {year_ago}"
        now = [by_date[latest].get(c) for c in cats]
        then = [by_date[year_ago].get(c) for c in cats]
        if None in now or None in then:
            return None, "category missing"
        return sum(now) - sum(then), None

    for name, cat in (("promoter_holding_change_4q", "promoter"), ("fii_change_4q", "fii"),
                      ("dii_change_4q", "dii"), ("mf_change_4q", "mutual_funds"),
                      ("institutional_change_4q", ("fii", "dii"))):
        v, why = change(cat)
        out.append(metric(isin, name, v, latest, "Q", BASIS, "pct_points", why))

    if pledge_by_date:
        dates = sorted(pledge_by_date)
        p = pledge_by_date[dates[-1]]
        out.append(metric(isin, "pledge_pct", p.pledged_pct_of_promoter, dates[-1], "Q", BASIS, "pct"))
        out.append(metric(isin, "pledge_pct_of_total", p.pledged_pct_of_total, dates[-1], "Q", BASIS, "pct"))
        rising = 0
        vals = [pledge_by_date[d].pledged_pct_of_promoter for d in dates]
        for i in range(len(vals) - 1, 0, -1):
            if vals[i] is not None and vals[i - 1] is not None and vals[i] > vals[i - 1]:
                rising += 1
            else:
                break
        out.append(metric(isin, "pledge_rising_quarters", float(rising), dates[-1], "Q", BASIS, "count"))
    else:
        out.append(metric(isin, "pledge_pct", None, latest, "Q", BASIS, "pct", "no pledge data"))
    return out
