"""Transparency score (module 5): 0-100 from documented components. No LLM.

Each component gives a sub-score 0..1 and has a weight. Components without data are left out and
the weights of the others are scaled up; ``coverage`` = share of the total weight with data.
All components and their inputs are stored in the metric meta.

| component            | weight | sub-score |
|----------------------|--------|-----------|
| concall_held         | 0.15 | quarters (of the last ``QUARTERS``) with an earnings-call transcript / quarters |
| transcript_on_time   | 0.10 | transcripts uploaded on time / transcripts. On time = within ``TRANSCRIPT_DAYS`` days after the results announcement of the quarter (SEBI: 5 working days after the call); without a results date: within 60 days (Q4: 75) after the quarter end |
| presentation         | 0.10 | quarters with an investor presentation / quarters |
| segment_detail       | 0.05 | 1 when XBRL has segment facts, else 0.5 (the company may have one segment) |
| guidance_specificity | 0.10 | mean over guidance rows of 0.5 x (has a number) + 0.5 x (has a due period) |
| filings_on_time      | 0.15 | 1 - overdue expected events (last 8 quarters) / 4, floor 0 |
| exchange_clarifications | 0.10 | 1 - clarifications sought by the exchange (last 12 months) / 3, floor 0 |
| restatements         | 0.05 | 0 when ``financial_fact.restated`` is true for a period of the last 3 years, else 1 |
| auditor_opinion      | 0.10 | 0 qualified / adverse / disclaimer opinion or qualification; 0.7 emphasis of matter; 1 clean |
| exchange_fines       | 0.10 | 1 - SOP fines (last 3 years) / 3, floor 0 |
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from stockintel.analytics.people import announcement_filter
from stockintel.analytics.timeseries import metric
from stockintel.core import models as m
from stockintel.core.contracts import MetricRecord
from stockintel.core.periods import add_months, fiscal_quarter, period_label, previous_quarter_end

QUARTERS = 4
TRANSCRIPT_DAYS = 10  # 5 working days after the call, the call is usually 0-3 days after the results

WEIGHTS: dict[str, float] = {
    "concall_held": 0.15, "transcript_on_time": 0.10, "presentation": 0.10, "segment_detail": 0.05,
    "guidance_specificity": 0.10, "filings_on_time": 0.15, "exchange_clarifications": 0.10, "restatements": 0.05,
    "auditor_opinion": 0.10, "exchange_fines": 0.10,
}


@dataclass
class TransparencyInputs:
    quarters: list[date]  # quarter ends that should have a call (latest QUARTERS)
    transcripts: dict[date, date] = field(default_factory=dict)  # quarter end -> upload date
    presentations: set[date] = field(default_factory=set)  # quarter ends
    results_dates: dict[date, date] = field(default_factory=dict)  # quarter end -> results announcement date
    has_segments: bool | None = None
    guidance: list[tuple[bool, bool]] | None = None  # (has number, has due period) per row
    overdue_events: int | None = None  # None = no expected-event data
    clarifications: int | None = None
    restated: bool | None = None
    audit_findings: list[str] | None = None  # extracted audit fact keys / opinion types; None = no facts
    fines: int | None = None


def _sub(name: str, value: float | None, **detail: Any) -> dict[str, Any]:
    return {"score": None if value is None else round(max(0.0, min(1.0, value)), 3), "weight": WEIGHTS[name],
            **{k: v for k, v in detail.items() if v is not None}}


def components(inp: TransparencyInputs) -> dict[str, dict[str, Any]]:
    qs = inp.quarters
    out: dict[str, dict[str, Any]] = {}
    if qs:
        held = [q for q in qs if q in inp.transcripts]
        out["concall_held"] = _sub("concall_held", len(held) / len(qs), quarters=len(qs), with_transcript=len(held))
        if held:
            late = []
            for q in held:
                uploaded = inp.transcripts[q]
                res = inp.results_dates.get(q)
                limit = res + timedelta(days=TRANSCRIPT_DAYS) if res else \
                    q + timedelta(days=75 if fiscal_quarter(q) == 4 else 60)
                if uploaded > limit:
                    late.append(period_label(q))
            out["transcript_on_time"] = _sub("transcript_on_time", 1 - len(late) / len(held), late=late or None)
        else:
            out["transcript_on_time"] = _sub("transcript_on_time", None, note="no transcripts")
        pres = [q for q in qs if q in inp.presentations]
        out["presentation"] = _sub("presentation", len(pres) / len(qs), with_presentation=len(pres))
    out["segment_detail"] = _sub("segment_detail", None if inp.has_segments is None else (1.0 if inp.has_segments else 0.5),
                                 has_segments=inp.has_segments)
    if inp.guidance:
        spec = sum(0.5 * n + 0.5 * d for n, d in inp.guidance) / len(inp.guidance)
        out["guidance_specificity"] = _sub("guidance_specificity", spec, rows=len(inp.guidance))
    else:
        out["guidance_specificity"] = _sub("guidance_specificity", None, note="no guidance rows")
    out["filings_on_time"] = _sub("filings_on_time", None if inp.overdue_events is None else 1 - inp.overdue_events / 4,
                                  overdue=inp.overdue_events)
    out["exchange_clarifications"] = _sub("exchange_clarifications",
                                          None if inp.clarifications is None else 1 - inp.clarifications / 3,
                                          count_12m=inp.clarifications)
    out["restatements"] = _sub("restatements", None if inp.restated is None else (0.0 if inp.restated else 1.0),
                               restated=inp.restated)
    if inp.audit_findings is None:
        out["auditor_opinion"] = _sub("auditor_opinion", None, note="no audit facts")
    else:
        f = set(inp.audit_findings)
        score = 0.0 if f & {"qualification", "qualified", "adverse", "disclaimer"} else \
            0.7 if f & {"emphasis_of_matter", "going_concern"} else 1.0
        out["auditor_opinion"] = _sub("auditor_opinion", score, findings=sorted(f) or None)
    out["exchange_fines"] = _sub("exchange_fines", None if inp.fines is None else 1 - inp.fines / 3, count_3y=inp.fines)
    return out


def score(comps: dict[str, dict[str, Any]]) -> tuple[float | None, float]:
    """(score 0-100 or None, coverage 0-1)."""
    avail = [(c["score"], c["weight"]) for c in comps.values() if c["score"] is not None]
    total = sum(WEIGHTS.values())
    w = sum(wt for _, wt in avail)
    if not avail or w == 0:
        return None, 0.0
    return round(100.0 * sum(s * wt for s, wt in avail) / w, 2), round(w / total, 3)


def transparency_metric(isin: str, inp: TransparencyInputs, period_end: date, basis: str) -> MetricRecord:
    comps = components(inp)
    value, coverage = score(comps)
    return metric(isin, "transparency_score", value, period_end, "TTM", basis, "score", "no transparency inputs",
                  components=comps, coverage=coverage)


# --------------------------------------------------------------------------- database


def _day(dt: datetime | date | None) -> date | None:
    if dt is None:
        return None
    return dt.date() if isinstance(dt, datetime) else dt


def load_inputs(session: Session, company: m.Company, as_of: date, quarters: int = QUARTERS) -> TransparencyInputs:
    fy_end = company.fy_end_month or 3
    # quarters whose call should have happened by now (results within 45-60 days)
    last = previous_quarter_end(as_of - timedelta(days=60), fy_end)
    qs = [last]
    while len(qs) < quarters:
        qs.append(previous_quarter_end(qs[-1], fy_end))
    qs.sort()
    docs = session.execute(
        select(m.Document.doc_type, m.Document.period_end, m.Document.published_at)
        .where(m.Document.company_id == company.id, m.Document.doc_type.in_(["transcript", "presentation"]))
    ).all()
    anns = session.execute(
        select(m.Announcement.classified_type, m.Announcement.announced_at, m.Announcement.classified_tags)
        .where(announcement_filter(session, company.id))
    ).all()
    transcripts: dict[date, date] = {}
    presentations: set[date] = set()

    def add(kind: str | None, when: date | None, pe: date | None) -> None:
        if when is None:
            return
        pe = pe or previous_quarter_end(when, fy_end)
        if kind == "transcript":
            transcripts[pe] = min(transcripts.get(pe, when), when)
        elif kind == "presentation":
            presentations.add(pe)

    for kind, pe, pub in docs:
        add(kind, _day(pub), pe)
    results_dates: dict[date, date] = {}
    clar = 0
    since_12m = as_of - timedelta(days=365)
    for kind, at, tags in anns:
        d = _day(at)
        add(kind, d, None)
        if kind == "results" and d:
            pe = previous_quarter_end(d, fy_end)
            results_dates[pe] = min(results_dates.get(pe, d), d)
        if "exchange_clarification" in (tags or []) and d and d >= since_12m:
            clar += 1
    ann_span = session.execute(
        select(func.min(m.Announcement.announced_at)).where(announcement_filter(session, company.id))
    ).scalar()
    clarifications = clar if ann_span is not None and _day(ann_span) <= since_12m + timedelta(days=30) else (
        clar if clar else None)
    has_segments = session.execute(
        select(func.count()).select_from(m.FinancialFact).where(
            m.FinancialFact.company_id == company.id, m.FinancialFact.statement == "segment",
            m.FinancialFact.dimension != "")
    ).scalar()
    any_facts = session.execute(
        select(func.count()).select_from(m.FinancialFact).where(m.FinancialFact.company_id == company.id)
    ).scalar()
    guidance = [(g.target_low is not None or g.target_high is not None, g.due_period_end is not None)
                for g in session.scalars(select(m.Guidance).where(m.Guidance.company_id == company.id))]
    ev = session.execute(
        select(func.count(), func.count().filter(m.ExpectedEvent.status == "overdue"))
        .where(m.ExpectedEvent.company_id == company.id, m.ExpectedEvent.period_end >= add_months(as_of, -24))
    ).one()
    restated = session.execute(
        select(func.bool_or(m.FinancialFact.restated)).where(
            m.FinancialFact.company_id == company.id, m.FinancialFact.period_end >= add_months(as_of, -36))
    ).scalar()
    audit_rows = session.execute(
        select(m.ExtractedFact.key, m.ExtractedFact.value).where(
            m.ExtractedFact.company_id == company.id, m.ExtractedFact.module == "audit", m.ExtractedFact.validated)
    ).all()
    findings: list[str] | None = None
    if audit_rows:
        findings = []
        for key, value in audit_rows:
            if key == "opinion":
                op = (value or {}).get("opinion_type")
                if op and op != "unmodified":
                    findings.append(op)
            elif key in ("qualification", "emphasis_of_matter", "going_concern"):
                findings.append(key)
    fines = session.execute(
        select(func.count()).select_from(m.RegulatoryAction).where(
            m.RegulatoryAction.company_id == company.id, m.RegulatoryAction.action_type == "fine",
            m.RegulatoryAction.match_status == "confirmed", m.RegulatoryAction.order_date >= add_months(as_of, -36))
    ).scalar()
    return TransparencyInputs(
        quarters=qs, transcripts={k: v for k, v in transcripts.items() if k in qs}, presentations=presentations & set(qs),
        results_dates=results_dates, has_segments=bool(has_segments) if any_facts else None,
        guidance=guidance or None, overdue_events=ev[1] if ev[0] else None, clarifications=clarifications,
        restated=bool(restated) if any_facts else None, audit_findings=findings, fines=int(fines or 0),
    )


def compute(session: Session, company: m.Company, as_of: date, period_end: date, basis: str) -> MetricRecord:
    return transparency_metric(company.isin, load_inputs(session, company, as_of), period_end, basis)


def summarize(comps: dict[str, dict[str, Any]]) -> Sequence[str]:
    """Short text lines for reports: components that pull the score down."""
    return [f"{k}: {c['score']}" for k, c in comps.items() if c["score"] is not None and c["score"] < 0.7]
