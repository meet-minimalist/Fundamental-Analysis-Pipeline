"""Parse stored text values again after a parser correction (pay, guidance, India Ratings amounts).

    python scripts/repair_parsed_values.py            # show the changes only
    python scripts/repair_parsed_values.py --apply    # save them; old values go to DATA_ROOT/repairs/

The original text of each value is in the database, so no document is read again. India Ratings amounts were
saved as crore but are million; ``--ratings-before`` limits that part to rows saved before the correction.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime

from sqlalchemy import select

from stockintel.core import models as m
from stockintel.core.config import get_settings
from stockintel.core.db import session_scope
from stockintel.extract.guidance import numbers_supported, parse_due_period, parse_target
from stockintel.extract.remuneration import parse_amount_inr, parse_change, parse_ratio


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--ratings-before", type=datetime.fromisoformat, help="UTC time; without it ratings are not changed")
    args = ap.parse_args()
    log: list[dict] = []
    with session_scope() as s:
        names = dict(s.execute(select(m.Company.id, m.Company.name)).all())

        def note(table: str, row, old: dict, new: dict, text: str) -> None:
            log.append({"table": table, "id": row.id, "company": names.get(row.company_id), "old": old, "new": new,
                        "text": text})

        for f in s.scalars(select(m.ExtractedFact).where(m.ExtractedFact.key == "kmp_remuneration")):
            v = dict(f.value or {})
            fresh = {"increase_pct": parse_change(v.get("increase_text")),
                     "ratio_to_median": parse_ratio(v.get("ratio_to_median_text"))}
            if v.get("amount_inr") is not None:
                fresh["amount_inr"] = parse_amount_inr(v.get("amount_text"), v.get("unit_text"))
            new = {k: x for k, x in fresh.items() if x is not None and v.get(k) is not None and x != v[k]}
            if new:
                note("extracted_fact", f, {k: v[k] for k in new}, new,
                     f"{v.get('name')}: {v.get('amount_text')} {v.get('unit_text')} | {v.get('increase_text')} | "
                     f"{v.get('ratio_to_median_text')}")
                if args.apply:
                    f.value = {**v, **new}

        for g in s.scalars(select(m.Guidance)):
            low, high, unit = parse_target(g.target_text or "")
            if (low is not None or high is not None) and not numbers_supported(g.target_text, g.quote or ""):
                low = high = None
            due = g.due_period_end
            if due and g.made_on and due < g.made_on:
                due = parse_due_period(g.quote, g.made_on)
                due = due if due and due >= g.made_on else None
            old = {"target_low": g.target_low, "target_high": g.target_high, "unit": g.unit,
                   "due_period_end": g.due_period_end, "status": g.status}
            new = {"target_low": low, "target_high": high, "unit": unit, "due_period_end": due}
            new = {k: x for k, x in new.items() if x != old[k]}
            if "unit" in new and g.unit == "inr_cr" and g.status in ("met", "partly_met", "missed"):
                new["status"] = "unverifiable"  # it was compared with an amount in rupees
            if new:
                note("guidance", g, {k: old[k] for k in {*new, "status"}}, new, g.target_text)
                if args.apply:
                    for k, x in new.items():
                        setattr(g, k, x)

        if args.ratings_before:
            R = m.RatingAction
            for r in s.scalars(select(R).where(R.agency == "India Ratings", R.source_ref.like("indra:%"),
                                               R.amount_cr.is_not(None), R.updated_at < args.ratings_before)):
                note("rating_action", r, {"amount_cr": r.amount_cr}, {"amount_cr": r.amount_cr / 10}, r.instrument or "")
                if args.apply:
                    r.amount_cr = r.amount_cr / 10
        if args.apply and log:
            out = get_settings().data_root / "repairs"
            out.mkdir(parents=True, exist_ok=True)
            path = out / f"{datetime.now(UTC):%Y%m%d-%H%M%S}.json"
            path.write_text(json.dumps(log, default=str, ensure_ascii=False, indent=1), encoding="utf-8")
            print("old values:", path)
    for x in log:
        print(x["table"], (x["company"] or "")[:18], x["old"], "->", x["new"], "|", " ".join(x["text"].split())[:110])
    print(len(log), "changes", "saved" if args.apply else "(not saved)")


if __name__ == "__main__":
    main()
