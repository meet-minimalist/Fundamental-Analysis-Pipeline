"""Report summaries written by a reader outside the pipeline (for example Claude in a session).

    python scripts/narratives.py export --top 10 --out data/handoff3     # facts -> packets/<ISIN>.json
    python scripts/narratives.py check  --out data/handoff3              # check results/<ISIN>.json
    python scripts/narratives.py import --out data/handoff3 --model NAME # save to DATA_ROOT/narratives

A result file is {"isin": ..., "sections": {"summary": "...", ...}}. A number that is not in the facts is an error.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import text

from stockintel.core.db import session_scope
from stockintel.core.storage import Storage
from stockintel.reports.fact_pack import build_fact_pack, load_previous_pack
from stockintel.reports.narrative import SECTIONS, allowed_numbers, check_numbers, saved_path

DROP_KEYS = {"src", "sources", "financials_src", "schema_version", "generated_at", "first_seen", "last_seen",
             "news", "narrative", "pe_history", "peer_level", "rule_id", "status_src"}
TOP = text("""select c.isin from score s join company c on c.id = s.company_id where c.in_pilot and s.pillar = 'total'
    and s.as_of = (select max(as_of) from score) order by s.value desc limit :n""")


def slim(obj: Any, key: str = "") -> Any:
    """Smaller facts for the writer: no source ids, no empty values, large INR amounts in crore."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in DROP_KEYS or k.startswith("eps"):  # EPS is not adjusted for splits
                continue
            v = slim(v, k)
            if v not in (None, "", [], {}):
                out[k] = v
        return out
    if isinstance(obj, list):
        return [slim(v, key) for v in obj]
    if isinstance(obj, float | int) and not isinstance(obj, bool):
        return f"{round(obj / 1e7, 1)} crore" if abs(obj) >= 1e6 else round(obj, 4)
    return obj


def packet(pack: dict[str, Any]) -> dict[str, Any]:
    p = slim(pack)
    # a score change can come from a change of the method or of the peers: not a company event
    p["changes"] = [c for c in p.get("changes", []) if c.get("kind") not in ("score", "pillar")]
    return p


def export(args: argparse.Namespace) -> None:
    (args.out / "packets").mkdir(parents=True, exist_ok=True)
    (args.out / "results").mkdir(parents=True, exist_ok=True)
    with session_scope() as s:
        isins = args.isin or [i for (i,) in s.execute(TOP, {"n": args.top})]
        for isin in isins:
            pack = build_fact_pack(s, isin, args.as_of, previous=load_previous_pack(s, isin, args.as_of))
            f = args.out / "packets" / f"{isin}.json"
            f.write_text(json.dumps(packet(pack), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
            (args.out / f"full_{isin}.json").write_text(json.dumps(pack, ensure_ascii=False, default=str), encoding="utf-8")
            print(isin, pack["company"]["name"], f.stat().st_size)


def check(args: argparse.Namespace) -> dict[str, dict]:
    good, bad = {}, 0
    for f in sorted((args.out / "packets").glob("*.json")):
        r = args.out / "results" / f.name
        if not r.exists():
            print(f"{f.stem}: no result")
            bad += 1
            continue
        res = json.loads(r.read_text(encoding="utf-8"))
        # exact facts, not the packet: a number rounded two times is an error (28.146 -> 28.15 -> 28.2)
        allowed = allowed_numbers(json.loads((args.out / f"full_{f.stem}.json").read_text(encoding="utf-8")))
        problems = [f"section {n} is missing" for n in SECTIONS if not res["sections"].get(n)]
        for n, t in res["sections"].items():
            problems += [f"{n}: number not in the facts: {d}" for d in check_numbers(t, allowed)[1]]
        print(f"{f.stem}: {problems if problems else 'ok'}")
        bad += bool(problems)
        if not problems:
            good[f.stem] = res["sections"]
    print(f"{len(good)} ok, {bad} with problems")
    return good


def save(args: argparse.Namespace) -> None:
    root = Storage().root
    for isin, sections in check(args).items():
        p = saved_path(root, isin)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"isin": isin, "as_of": args.as_of.isoformat(), "model": args.model,
                                 "sections": sections}, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("export", "check", "import"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--isin", action="append")
    ap.add_argument("--model", default="unknown")
    args = ap.parse_args()
    {"export": export, "check": check, "import": save}[args.what](args)


if __name__ == "__main__":
    sys.exit(main())
