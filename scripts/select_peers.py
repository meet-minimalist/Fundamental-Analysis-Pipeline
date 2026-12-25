"""Select peer companies for the pilot companies and print their ISINs (numbers only, no documents).

    python scripts/select_peers.py --per-group 6 > data/peers.lst

For each pilot basic industry: the companies with the traded value nearest to the pilot companies.
When a basic industry has too few companies, the rest comes from the wider industry.
"""
from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict

from sqlalchemy import text

from stockintel.core.db import session_scope

QUERY = text("""
    select c.isin, c.name, c.in_pilot, c.industry_basic, c.industry, t.v from company c
    join (select company_id, avg(close * volume) v from price_daily where exchange = 'NSE'
          and trade_date > (select max(trade_date) from price_daily) - 60 group by 1) t on t.company_id = c.id
    where c.industry_basic is not null and t.v > 0""")


def nearest(cands: list, size: float) -> list:
    """Candidates in order of distance (log scale) from the traded value ``size``."""
    return sorted(cands, key=lambda r: abs(math.log(float(r.v)) - size))


def select(rows: list, per_group: int) -> dict[str, list]:
    """{basic industry: chosen rows}. A company is chosen one time only."""
    pilots, others = defaultdict(list), [r for r in rows if not r.in_pilot]
    for r in rows:
        if r.in_pilot:
            pilots[r.industry_basic].append(r)
    out: dict[str, list] = {}
    used: set[str] = set()
    for basic, group in sorted(pilots.items()):
        size = sum(math.log(float(p.v)) for p in group) / len(group)
        same = nearest([r for r in others if r.industry_basic == basic], size)[:per_group]
        wider = nearest([r for r in others if r.industry == group[0].industry and r.industry_basic != basic], size)
        # peers from the wider industry can be shared between groups, so they count also when already used
        chosen = same + wider[: per_group - len(same)]
        out[basic] = [r for r in chosen if r.isin not in used]
        used.update(r.isin for r in chosen)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--per-group", type=int, default=6)
    args = ap.parse_args()
    with session_scope() as s:
        rows = s.execute(QUERY).all()
    for basic, chosen in select(rows, args.per_group).items():
        print(f"{basic}: {', '.join(r.name[:24] for r in chosen)}", file=sys.stderr)
        for r in chosen:
            print(r.isin)


if __name__ == "__main__":
    main()
