"""Old results (XBRL) and old daily prices for a set of companies. Safe to stop and start again.

    python scripts/backfill_history.py results --from 2021-04-01
    python scripts/backfill_history.py prices  --from 2021-04-01 --to 2025-12-28

Default set: the pilot companies. ``--isin-file`` gives other companies (one ISIN per line).
Price files stay in DATA_ROOT/raw/bhavcopy, so more companies need no second download.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select

from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.db import session_scope
from stockintel.core.storage import Storage
from stockintel.jobs import flows
from stockintel.markets.india import exchange_service as ex
from stockintel.markets.india.exchange_common import parse_nse_legacy_bhavcopy, parse_udiff_bhavcopy


def isins(args: argparse.Namespace) -> list[str]:
    if args.isin_file:
        return sorted({x.strip() for x in Path(args.isin_file).read_text(encoding="utf-8").split() if x.strip()})
    with session_scope() as s:
        return sorted(s.execute(select(m.Company.isin).where(m.Company.in_pilot)).scalars())


def results(args: argparse.Namespace) -> None:
    todo = isins(args)
    for i, isin in enumerate(todo, 1):
        try:
            r = flows.ingest_results_xbrl(isin, from_date=args.start, one_basis=args.one_basis)
            print(f"{i}/{len(todo)} {isin} filings={r['filings']} parsed={r['parsed']} skipped={r['skipped']} "
                  f"facts={r['facts_saved']} errors={len(r['errors'])} {r['errors'][:1] or ''}", flush=True)
        except Exception as exc:  # the next company must still run
            print(f"{i}/{len(todo)} {isin} FAILED {type(exc).__name__}: {str(exc)[:200]}", flush=True)


def prices(args: argparse.Namespace) -> None:
    folder = Path(Storage().root) / "raw" / "bhavcopy"
    folder.mkdir(parents=True, exist_ok=True)
    want = set(isins(args))
    symbols = set(flows.nse_symbols(sorted(want)))
    # A split gives a new ISIN, a rename gives a new symbol. The first 9 characters (issuer + share type) stay.
    by_issuer = {i[:9]: i for i in want}
    d, end, days, saved, failed = args.start, args.end, 0, 0, []
    with ex._nse() as nse:
        while d <= end:
            if d.weekday() < 5:
                f, none = folder / f"nse_{d:%Y%m%d}.zip", folder / f"nse_{d:%Y%m%d}.none"
                try:
                    if not f.exists() and not none.exists():
                        data = nse.bhavcopy_file(d)
                        (f if data else none).write_bytes(data or b"")
                    if f.exists():
                        raw = f.read_bytes()
                        bars = parse_udiff_bhavcopy(raw, "NSE") if d.year >= 2024 else parse_nse_legacy_bhavcopy(raw)
                        bars = [b for b in bars if b.trade_date == d
                                and (b.isin in want or b.isin[:9] in by_issuer or b.symbol in symbols)]
                        for b in bars:
                            b.isin = by_issuer.get(b.isin[:9], b.isin)
                        with session_scope() as s:
                            saved += repo.save_prices(s, bars)
                        days += 1
                except Exception as exc:
                    failed.append(d.isoformat())
                    print(f"{d} FAILED {type(exc).__name__}: {str(exc)[:160]}", flush=True)
                if days and days % 50 == 0:
                    print(f"{d} days={days} saved={saved}", flush=True)
            d += timedelta(days=1)
    print(f"done days={days} saved={saved} failed={failed}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("results", "prices"))
    ap.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    ap.add_argument("--to", dest="end", type=date.fromisoformat, default=date.today())
    ap.add_argument("--isin-file")
    ap.add_argument("--one-basis", action="store_true", help="results: consolidated only, if it exists (peers)")
    args = ap.parse_args()
    {"results": results, "prices": prices}[args.what](args)


if __name__ == "__main__":
    main()
