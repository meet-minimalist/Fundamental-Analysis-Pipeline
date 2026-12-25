"""Get the industry of the most traded NSE companies from BSE, so that the pilot companies get real peer groups.

    python scripts/sync_peer_industries.py --top 1500

Companies that have an industry are skipped, so the script is safe to stop and start again.
"""
from __future__ import annotations

import argparse

from sqlalchemy import text

from stockintel.core.db import session_scope
from stockintel.markets.india import exchange_service as ex

BATCH = 50

QUERY = text("""
    with t as (
        select company_id, avg(close * volume) as turnover from price_daily
        where exchange = 'NSE' and trade_date > (select max(trade_date) from price_daily) - 60
        group by company_id order by 2 desc nulls last limit :top)
    select c.isin, l.symbol from t join company c on c.id = t.company_id
    join listing l on l.company_id = c.id and l.exchange = 'BSE'
    where c.industry_basic is null and l.symbol is not null
    order by t.turnover desc nulls last""")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--top", type=int, default=1500, help="number of companies by average traded value")
    ap.add_argument("--limit", type=int, default=0, help="stop after this number (test)")
    args = ap.parse_args()
    codes = {isin: lst["BSE"] for isin, lst in ex._listings_by_isin().items() if "BSE" in lst}
    with session_scope() as s:
        todo = [(i, codes[i]) for i, _ in s.execute(QUERY, {"top": args.top}).all() if codes.get(i)]
    todo = todo[: args.limit or None]
    print(f"to do: {len(todo)}", flush=True)
    found = 0
    for n in range(0, len(todo), BATCH):
        part = todo[n:n + BATCH]
        with ex._bse(cache_ttl_hours=ex.INDUSTRY_CACHE_HOURS) as bse:
            by_code = bse.industry_classification([code for _, code in part])
        infos = []
        for isin, code in part:
            if rec := by_code.get(code):
                rec.isin = isin  # the company that we asked for
                infos.append(rec)
        found += ex.update_industries(infos)
        print(f"{n + len(part)}/{len(todo)} updated={found}", flush=True)
        if not infos:
            print("a full batch gave no data: stop, the source possibly refuses requests", flush=True)
            break


if __name__ == "__main__":
    main()
