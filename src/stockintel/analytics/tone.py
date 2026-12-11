"""Tone over quarters and the ``tone_consistency`` metric (module 3).

Input: one ``tone_summary`` fact per transcript (``extract.management_tone``), keyed by the
quarter the call discusses, and the actual results of those quarters from XBRL.

``tone_consistency`` (0-100, higher = tone matches reality and is steady):

* results direction of a quarter = sign of the year-on-year growth of PAT (revenue when PAT is
  missing; growth helper of ``analytics.timeseries``);
* tone direction = sign of (tone of the quarter - median tone of all quarters); the median removes
  the speaking style of a management team that is always upbeat;
* ``agreement`` = share of quarters where both directions are the same (a zero counts as agreement);
* ``stability`` = 1 / (1 + 4 x standard deviation of the tone scores) (tone scores are -1 .. +1);
* ``tone_consistency = 100 x (0.6 x agreement + 0.4 x stability)``. At least 3 quarters with both
  tone and results are needed, else the value is None with a reason.

``optimism_with_bad_results`` counts quarters with tone above the median and falling results.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from stockintel.analytics.timeseries import FinData, growth, metric
from stockintel.core import models as m
from stockintel.core.contracts import MetricRecord
from stockintel.core.periods import add_months, period_label

MIN_QUARTERS = 3
AGREEMENT_WEIGHT, STABILITY_WEIGHT = 0.6, 0.4


@dataclass
class QuarterTone:
    period_end: date
    tone_score: float
    hedging_rate: float | None = None
    evasive_count: int | None = None
    method: str | None = None
    document_id: int | None = None


def _sign(x: float | None) -> int:
    return 0 if not x else (1 if x > 0 else -1)


def results_direction(fd: FinData | None, qend: date) -> tuple[float | None, str | None]:
    """YoY growth in percent of PAT (else revenue) of the quarter; (None, None) when not available."""
    if fd is None or fd.empty:
        return None, None
    prev = add_months(qend, -12)
    for item in ("pat", "revenue"):
        g, _ = growth(fd.quarter(item, qend).value, fd.quarter(item, prev).value)
        if g is not None:
            return g, item
    return None, None


def tone_consistency(tones: Sequence[QuarterTone], fd: FinData | None) -> tuple[float | None, dict[str, Any]]:
    """(value 0-100 or None, details for metric meta). See the module docstring."""
    rows = []
    for t in sorted(tones, key=lambda x: x.period_end):
        g, item = results_direction(fd, t.period_end)
        rows.append({"period": period_label(t.period_end), "period_end": t.period_end.isoformat(),
                     "tone": round(t.tone_score, 4), "results_growth_pct": None if g is None else round(g, 2),
                     "results_item": item, "hedging_rate": t.hedging_rate, "evasive_count": t.evasive_count})
    scores = [t.tone_score for t in tones]
    details: dict[str, Any] = {"quarters": rows, "method": sorted({t.method for t in tones if t.method})}
    both = [r for r in rows if r["results_growth_pct"] is not None]
    if len(both) < MIN_QUARTERS:
        details["reason"] = f"needs {MIN_QUARTERS} quarters with tone and results, have {len(both)}"
        return None, details
    med = statistics.median(scores)
    agree = 0
    optimism_bad = 0
    for r in both:
        td, rd = _sign(r["tone"] - med), _sign(r["results_growth_pct"])
        if td == rd or td == 0 or rd == 0:
            agree += 1
        if td > 0 and rd < 0:
            optimism_bad += 1
    agreement = agree / len(both)
    sd = statistics.pstdev(scores) if len(scores) > 1 else 0.0
    stability = 1.0 / (1.0 + 4.0 * sd)
    value = 100.0 * (AGREEMENT_WEIGHT * agreement + STABILITY_WEIGHT * stability)
    details.update({"agreement": round(agreement, 3), "stability": round(stability, 3), "tone_sd": round(sd, 4),
                    "median_tone": round(med, 4), "optimism_with_bad_results": optimism_bad,
                    "latest_tone": rows[-1]["tone"], "tone_change_last": round(rows[-1]["tone"] - rows[-2]["tone"], 4)
                    if len(rows) > 1 else None})
    return round(value, 2), details


def tone_metric(isin: str, tones: Sequence[QuarterTone], fd: FinData | None, period_end: date,
                basis: str) -> MetricRecord:
    value, details = tone_consistency(tones, fd)
    reason = details.pop("reason", None) if value is None else None
    if not tones:
        reason = "no transcript tone yet"
    return metric(isin, "tone_consistency", value, period_end, "TTM", basis, "score", reason, **details)


def load_tones(session: Session, company_id: int) -> list[QuarterTone]:
    """Latest ``tone_summary`` per quarter of a company."""
    rows = session.execute(
        select(m.ExtractedFact.period_end, m.ExtractedFact.value, m.ExtractedFact.document_id, m.ExtractedFact.id)
        .where(m.ExtractedFact.company_id == company_id, m.ExtractedFact.module == "management_tone",
               m.ExtractedFact.key == "tone_summary")
        .order_by(m.ExtractedFact.id)
    ).all()
    by_q: dict[date, QuarterTone] = {}
    for pe, value, doc_id, _ in rows:
        if pe is None or (value or {}).get("tone_score") is None:
            continue
        by_q[pe] = QuarterTone(pe, float(value["tone_score"]), value.get("hedging_rate"), value.get("evasive_count"),
                               value.get("method"), doc_id)
    return [by_q[k] for k in sorted(by_q)]
