"""Pick the pilot universe: N random small caps from the Nifty Smallcap 250, spread across sectors.

Usage:  .venv/Scripts/python scripts/sample_pilot_universe.py [--n 50] [--seed 20261210]
Writes config/universe.yaml (keeps an existing ``watchlist``).
"""

from __future__ import annotations

import argparse
import csv
import io
import random
from collections import defaultdict
from datetime import date

import yaml

from stockintel.core.config import CONFIG_DIR, load_yaml
from stockintel.core.http import HttpClient, HttpError

SOURCES = [
    ("niftyindices", "https://www.niftyindices.com/IndexConstituent/ind_niftysmallcap250list.csv"),
    ("nse", "https://nsearchives.nseindia.com/content/indices/ind_niftysmallcap250list.csv"),
]
MIN_FINANCIALS = 4  # make sure bank / NBFC / insurance templates get tested


def fetch_constituents() -> tuple[list[dict[str, str]], str]:
    errors = []
    for source, url in SOURCES:
        try:
            with HttpClient(source) as http:
                text = http.get_text(url)
            rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
            if len(rows) > 200:
                return rows, url
            errors.append(f"{url}: only {len(rows)} rows")
        except HttpError as exc:
            errors.append(f"{url}: {exc}")
    raise SystemExit("Could not fetch the index list:\n" + "\n".join(errors))


def allocate(groups: dict[str, list[dict]], n: int) -> dict[str, int]:
    total = sum(len(v) for v in groups.values())
    raw = {k: n * len(v) / total for k, v in groups.items()}
    alloc = {k: int(x) for k, x in raw.items()}
    for k in sorted(raw, key=lambda k: raw[k] - alloc[k], reverse=True)[: n - sum(alloc.values())]:
        alloc[k] += 1
    fin = "Financial Services"
    if fin in groups and alloc.get(fin, 0) < MIN_FINANCIALS:
        need = min(MIN_FINANCIALS, len(groups[fin])) - alloc.get(fin, 0)
        for k in sorted(alloc, key=lambda k: alloc[k], reverse=True):
            if need <= 0:
                break
            if k != fin and alloc[k] > 1:
                alloc[k] -= 1
                alloc[fin] += 1
                need -= 1
    return alloc


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--seed", type=int, default=20261210)
    args = ap.parse_args()

    rows, url = fetch_constituents()
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["Industry"].strip()].append(r)
    rng = random.Random(args.seed)
    picked = []
    for industry, k in sorted(allocate(groups, args.n).items()):
        members = sorted(groups[industry], key=lambda r: r["Symbol"])
        for r in rng.sample(members, k):
            picked.append(
                {
                    "symbol": r["Symbol"].strip(),
                    "isin": r["ISIN Code"].strip(),
                    "name": r["Company Name"].strip(),
                    "industry": industry,
                }
            )
    picked.sort(key=lambda r: (r["industry"], r["symbol"]))

    try:
        watchlist = load_yaml("universe").get("watchlist", [])
    except FileNotFoundError:
        watchlist = []
    header = (
        f"# Pilot universe: {len(picked)} random small caps from the Nifty Smallcap 250,\n"
        f"# spread across industries (seed {args.seed}). Source: {url} ({date.today()}).\n"
        "# Edit freely. Re-generate: .venv/Scripts/python scripts/sample_pilot_universe.py\n"
    )
    body = yaml.safe_dump(
        {"source": url, "fetched_on": date.today().isoformat(), "seed": args.seed,
         "companies": picked, "watchlist": watchlist},
        sort_keys=False, allow_unicode=True, width=120,
    )
    (CONFIG_DIR / "universe.yaml").write_text(header + body, encoding="utf-8")
    print(f"Wrote {len(picked)} companies to config/universe.yaml")
    for industry, k in sorted(allocate(groups, args.n).items()):
        print(f"  {k:2d}  {industry}")


if __name__ == "__main__":
    main()
