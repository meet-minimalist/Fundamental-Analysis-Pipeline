"""Run LLM extraction on all parsed deep-tier / pilot documents that have no LLM facts yet.

Inline (no job queue), resumable: a document with LLM facts is skipped on the next start.
The 24x7 system does the same through the job queue (jobs/tasks.py); this script is for a
first full run and for measuring time.

    .venv/Scripts/python scripts/run_llm_pending.py --out data/runs/llm_pilot.jsonl
    .venv/Scripts/python scripts/run_llm_pending.py --isin INE864I01014 --limit 5
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text

from stockintel.core.db import session_scope
from stockintel.core.logging import get_logger
from stockintel.core.power import keep_awake
from stockintel.jobs.flows import pending_llm_documents, run_extractors

log = get_logger("run_llm_pending")

# small documents first: results arrive early, and a long annual report does not block the rest
TYPE_ORDER = {"rating_rationale": 0, "presentation": 1, "transcript": 2, "annual_report": 3}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--isin", action="append", help="Only these companies (repeat)")
    ap.add_argument("--doc-type", action="append", help="Only these document types (repeat)")
    ap.add_argument("--limit", type=int, default=None, help="At most this many documents")
    ap.add_argument("--out", default="data/runs/llm_pending.jsonl")
    args = ap.parse_args()

    docs = pending_llm_documents(limit=100000)
    if args.isin:
        docs = [d for d in docs if d["isin"] in set(args.isin)]
    if args.doc_type:
        docs = [d for d in docs if d["doc_type"] in set(args.doc_type)]
    docs.sort(key=lambda d: (TYPE_ORDER.get(d["doc_type"], 9), d["isin"]))
    if args.limit:
        docs = docs[: args.limit]
    with session_scope() as s:
        pages = dict(s.execute(text("SELECT id, pages FROM document WHERE id = ANY(:ids)"),
                               {"ids": [d["document_id"] for d in docs]}).all()) if docs else {}
    log.info("LLM extraction: %d documents waiting", len(docs))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with keep_awake(), out.open("a", encoding="utf-8") as fh:
        for i, d in enumerate(docs, 1):
            t0 = time.monotonic()
            res = run_extractors(d["document_id"])
            secs = round(time.monotonic() - t0, 1)
            row = {"at": datetime.now(UTC).isoformat(timespec="seconds"), **d, "pages": pages.get(d["document_id"]),
                   "seconds": secs, "status": res.get("status"), "facts": res.get("facts"),
                   "errors": (res.get("errors") or [])[:5]}
            fh.write(json.dumps(row, default=str) + "\n")
            fh.flush()
            total = sum((res.get("facts") or {}).values())
            log.info("[%d/%d] doc %s %s %s: %s facts in %.0fs (%s) | elapsed %.0f min", i, len(docs), d["document_id"],
                     d["doc_type"], d["isin"], total, secs, res.get("status"), (time.monotonic() - started) / 60)
            if res.get("status") == "llm_unavailable":
                log.error("LLM server not available: stop. Start it again and re-run this script.")
                break


if __name__ == "__main__":
    main()
