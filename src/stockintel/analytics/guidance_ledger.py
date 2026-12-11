"""Say-do ledger (module 4): resolve management guidance and compute ``guidance_hit_rate``.

Resolution rules for a guidance row whose due period has passed:

* **Numeric metrics** (code, never the LLM): ``revenue_growth``, ``revenue``, ``ebitda_margin``,
  ``pat_margin``, ``capex``, ``debt_reduction``. The actual value comes from ``financial_fact``
  (through ``analytics.timeseries.FinData``) for the due period: a fiscal-year end -> the fiscal
  year; another quarter end -> that quarter (growth = year on year). Target = ``target_low``
  (or ``target_high`` for "up to" targets); all these metrics are "higher is better":

  - ``met``         actual >= target
  - ``partly_met``  actual >= target - tolerance (percentage points for % metrics,
                    ``relative_tolerance`` x target for amounts)
  - ``missed``      otherwise
  - ``unverifiable`` the results of the due period are still missing ``results_lag_days``
                    after the period end, or the target has no usable number / unit.

* **Text targets** (plant commissioning, product launch, capacity, orders ...): the LLM reads
  later transcripts / presentations / announcement subjects of the company and answers met /
  missed / delayed / not_mentioned **with a verbatim quote**, checked by ``extract.evidence``.
  ``met`` -> met; ``missed`` or ``delayed`` -> missed; nothing found -> ``dropped`` when the
  guidance was not repeated in a later call, else ``unverifiable``. Without an LLM the row stays
  ``pending`` (resolution note "needs LLM").
* Guidance without a due period is due ``assumed_due_quarters`` quarters after the call.

``hit_rate = (met + 0.5 x partly_met) / (met + partly_met + missed + dropped) x 100``. The trend
is the hit rate per due quarter over the last ``trend_quarters`` quarters, with a least-squares
slope (points per quarter). Tolerances are configurable (``config/scoring.yaml`` key
``management.ledger``, else ``LedgerConfig`` defaults).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from stockintel.analytics.timeseries import FinData, growth, metric, safe_div
from stockintel.core import models as m
from stockintel.core.config import load_yaml
from stockintel.core.contracts import GuidanceStatus, MetricRecord
from stockintel.core.logging import get_logger
from stockintel.core.periods import (
    add_months,
    fiscal_year,
    fiscal_year_end,
    period_label,
    previous_quarter_end,
)
from stockintel.extract.evidence import validate_evidence
from stockintel.extract.guidance import NUMERIC_METRICS
from stockintel.llm.base import LLM, LLMError
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, page_marker, register
from stockintel.llm.schemas import EvidenceItem

log = get_logger(__name__)

PCT_METRICS = {"revenue_growth", "ebitda_margin", "pat_margin"}
CRORE = 1e7
RESOLVED = (GuidanceStatus.MET, GuidanceStatus.PARTLY_MET, GuidanceStatus.MISSED, GuidanceStatus.DROPPED)


@dataclass
class LedgerConfig:
    pct_point_tolerance: float = 2.0  # % metrics: partly met within this many percentage points
    relative_tolerance: float = 0.10  # amounts: partly met within 10 % of the target
    results_lag_days: int = 75  # results of a period are expected within this many days
    assumed_due_quarters: int = 4  # guidance without a period is due after 4 quarters
    trend_quarters: int = 8
    max_text_checks: int = 4  # later documents read by the LLM per text target

    @classmethod
    def load(cls) -> LedgerConfig:
        try:
            cfg = ((load_yaml("scoring") or {}).get("management") or {}).get("ledger") or {}
        except Exception:  # noqa: BLE001 - config is optional here
            cfg = {}
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in cfg.items() if k in known})


@dataclass
class LedgerItem:
    """One guidance row as plain data (from the database or hand-made in tests)."""

    id: int | None
    metric: str
    target_text: str
    target_low: float | None
    target_high: float | None
    unit: str | None
    due_period_end: date | None
    made_on: date | None
    status: str = GuidanceStatus.PENDING.value
    repeated_in: list[dict[str, Any]] = field(default_factory=list)
    quote: str = ""

    def effective_due(self, cfg: LedgerConfig, fy_end_month: int = 3) -> date | None:
        if self.due_period_end:
            return self.due_period_end
        if self.made_on is None:
            return None
        base = previous_quarter_end(self.made_on, fy_end_month)
        return previous_quarter_end(add_months(base, 3 * cfg.assumed_due_quarters) + timedelta(days=1), fy_end_month)


@dataclass
class Resolution:
    status: str
    actual: float | None = None
    target: float | None = None
    unit: str | None = None
    how: str = ""
    evidence: dict[str, Any] | None = None  # {"quote", "page", "document_id"} for text checks
    document_id: int | None = None

    def as_json(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v not in (None, "")}


# --------------------------------------------------------------------------- numeric checks


def actual_value(metric_name: str, due: date, fd: FinData, made_on: date | None = None) -> tuple[float | None, str]:
    """Actual value of a numeric guidance metric for the due period (crore for amounts, % for ratios)."""
    is_fy = due.month == fd.fy_end_month and due == fiscal_year_end(fiscal_year(due, fd.fy_end_month), fd.fy_end_month)
    prev = add_months(due, -12)
    prev = fiscal_year_end(fiscal_year(prev, fd.fy_end_month), fd.fy_end_month) if is_fy else prev
    get = (lambda item, end: fd.fy(item, end).value) if is_fy else (lambda item, end: fd.quarter(item, end).value)
    label = period_label(due, "FY" if is_fy else "Q", fd.fy_end_month)
    if metric_name == "revenue_growth":
        g, why = growth(get("revenue", due), get("revenue", prev))
        return (None, why or "revenue missing") if g is None else (g, f"revenue growth {label} vs a year earlier")
    if metric_name == "revenue":
        v = get("revenue", due)
        return (None, "revenue missing") if v is None else (v / CRORE, f"revenue {label}, INR crore")
    if metric_name in ("ebitda_margin", "pat_margin"):
        item = "ebitda" if metric_name == "ebitda_margin" else "pat"
        r = safe_div(get(item, due), get("revenue", due))
        return (None, f"{item} or revenue missing") if r is None else (r * 100.0, f"{item} / revenue {label}")
    if metric_name == "capex":
        v = fd.fy("capex", due).value if is_fy else fd.ttm("capex", due).value
        return (None, "capex missing") if v is None else (v / CRORE, f"capex {label if is_fy else 'TTM ' + label}, INR crore")
    if metric_name == "debt_reduction":
        dates = fd.bs_dates("total_debt")
        start = max((d for d in dates if made_on and d <= made_on), default=None)
        end = max((d for d in dates if d <= due), default=None)
        if start is None or end is None or end <= start:
            return None, "total debt at the call date or at the due date missing"
        reduction = (fd.bs("total_debt", start) or 0.0) - (fd.bs("total_debt", end) or 0.0)
        return reduction / CRORE, f"total debt {start} -> {end}, reduction in INR crore"
    return None, f"no numeric check for {metric_name}"


def judge(actual: float, target: float, metric_name: str, cfg: LedgerConfig) -> str:
    tol = cfg.pct_point_tolerance if metric_name in PCT_METRICS else abs(target) * cfg.relative_tolerance
    if actual >= target:
        return GuidanceStatus.MET.value
    if actual >= target - tol:
        return GuidanceStatus.PARTLY_MET.value
    return GuidanceStatus.MISSED.value


def _usable_unit(item: LedgerItem) -> bool:
    if item.metric in PCT_METRICS:
        return item.unit in ("pct", None)
    return item.unit == "inr_cr"


def resolve_numeric(item: LedgerItem, fd: FinData | None, as_of: date, cfg: LedgerConfig,
                    fy_end_month: int = 3) -> Resolution | None:
    """Resolution of a numeric guidance item, or None while it is not due / results may still come."""
    due = item.effective_due(cfg, fy_end_month)
    if due is None or due > as_of:
        return None
    target = item.target_low if item.target_low is not None else item.target_high
    if target is None or not _usable_unit(item):
        return Resolution(GuidanceStatus.UNVERIFIABLE.value, how="target has no usable number or unit")
    actual, how = (None, "no financial data") if fd is None or fd.empty else actual_value(item.metric, due, fd, item.made_on)
    if actual is None:
        if as_of >= due + timedelta(days=cfg.results_lag_days):
            return Resolution(GuidanceStatus.UNVERIFIABLE.value, target=target, unit=item.unit, how=how)
        return None
    return Resolution(judge(actual, target, item.metric, cfg), actual=round(actual, 4), target=target,
                      unit=item.unit or "pct", how=how)


# --------------------------------------------------------------------------- text checks (LLM)


class TextCheck(EvidenceItem):
    status: Literal["met", "missed", "delayed", "not_mentioned"]
    summary: str = Field(description="One sentence in plain words.")


class TextCheckOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    checks: list[TextCheck] = Field(default_factory=list)


TEXT_CHECK_PROMPT = register(
    PromptTemplate(
        name="guidance_check",
        description="Did a later document report that a text promise (plant, product, capacity) was kept?",
        system=(
            "You check a promise that the management of an Indian listed company made earlier.\n"
            "Read the later document text. Return one item in checks:\n"
            "- met: the text says the promise is done (plant commissioned, product launched, target reached).\n"
            "- delayed: the text says it is late or moved to a later date.\n"
            "- missed: the text says it was not achieved or was cancelled.\n"
            "- not_mentioned: the text does not talk about it. Then return an empty checks list.\n\n" + EVIDENCE_RULES
        ),
        user=(
            "Promise ({{ metric }}, due {{ due }}): {{ target }}\nOriginal words: {{ quote }}\n\n"
            "Later document ({{ doc_title }}):\n{{ text }}"
        ),
    )
)

_STOP = set(["the", "a", "an", "of", "to", "in", "and", "for", "with", "by", "on", "at", "is", "are", "be", "will", "we", "our", "this", "that", "from", "as", "it", "its", "into", "next", "year", "years", "quarter", "quarters", "fy", "expect", "target", "plan", "around", "about"])


def keywords(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z\-]{2,}", (text or "").lower()) if w not in _STOP}


@dataclass
class LaterDoc:
    """A later document for text checks: pages (index 0 = page 1)."""

    document_id: int | None
    made_on: date
    title: str
    pages: list[str]


def resolve_text(
    item: LedgerItem, later: Sequence[LaterDoc], llm: LLM, as_of: date, cfg: LedgerConfig, fy_end_month: int = 3,
) -> Resolution | None:
    """LLM check of a text target against later documents; None = not due yet or still open."""
    due = item.effective_due(cfg, fy_end_month)
    if due is None or due > as_of:
        return None
    keys = keywords(item.target_text) | keywords(item.quote)
    checked = 0
    for doc in sorted(later, key=lambda d: d.made_on):
        if item.made_on and doc.made_on <= item.made_on:
            continue
        scored = sorted(((len(keys & keywords(t)), i + 1) for i, t in enumerate(doc.pages)), reverse=True)
        pages = sorted(p for hits, p in scored[:3] if hits >= 2)
        if not pages:
            continue
        checked += 1
        if checked > cfg.max_text_checks:
            break
        text = "\n\n".join(f"{page_marker(p)}\n{doc.pages[p - 1]}" for p in pages)
        messages = TEXT_CHECK_PROMPT.render(metric=item.metric, due=due.isoformat(), target=item.target_text,
                                            quote=item.quote, doc_title=doc.title, text=text)
        try:
            out = llm.structured("extract", messages, TextCheckOutput)
        except LLMError as exc:
            log.info("Text check failed for guidance %s: %s", item.id, exc)
            raise
        for chk in out.checks:
            if chk.status == "not_mentioned":
                continue
            ev = validate_evidence(chk.evidence.quote, chk.evidence.page, doc.pages)
            if not ev.ok:
                continue
            evidence = {"quote": chk.evidence.quote, "page": ev.corrected_page, "document_id": doc.document_id,
                        "summary": chk.summary}
            if chk.status == "met":
                return Resolution(GuidanceStatus.MET.value, how="LLM text check", evidence=evidence,
                                  document_id=doc.document_id)
            if chk.status == "missed" or doc.made_on > due:
                return Resolution(GuidanceStatus.MISSED.value, how=f"LLM text check: {chk.status}", evidence=evidence,
                                  document_id=doc.document_id)
    if as_of < due + timedelta(days=cfg.results_lag_days):
        return None
    repeated_later = any((r.get("made_on") or "") > (item.made_on.isoformat() if item.made_on else "")
                         for r in item.repeated_in)
    after_due = [d for d in later if d.made_on > due]
    if not repeated_later and after_due:
        return Resolution(GuidanceStatus.DROPPED.value, how="not repeated in later calls and not reported as done")
    return Resolution(GuidanceStatus.UNVERIFIABLE.value, how="no later document confirms or denies it")


# --------------------------------------------------------------------------- ledger


def resolve_items(
    items: Sequence[LedgerItem],
    fd: FinData | None,
    as_of: date,
    *,
    cfg: LedgerConfig | None = None,
    later: Sequence[LaterDoc] = (),
    llm: LLM | None = None,
    fy_end_month: int = 3,
) -> dict[int | None, Resolution]:
    """Resolutions for pending items (key = item id; items with a final status are skipped)."""
    cfg = cfg or LedgerConfig()
    out: dict[int | None, Resolution] = {}
    llm_ok = llm is not None
    for it in items:
        if it.status != GuidanceStatus.PENDING.value:
            continue
        if it.metric in NUMERIC_METRICS and (it.target_low is not None or it.target_high is not None):
            res = resolve_numeric(it, fd, as_of, cfg, fy_end_month)
        elif it.metric in NUMERIC_METRICS and it.unit is None and it.target_low is None and it.target_high is None \
                and not llm_ok:
            res = resolve_numeric(it, fd, as_of, cfg, fy_end_month)  # -> unverifiable when due
        else:
            if not llm_ok:
                due = it.effective_due(cfg, fy_end_month)
                if due is not None and due <= as_of:
                    out[it.id] = Resolution(GuidanceStatus.PENDING.value, how="needs LLM")
                continue
            try:
                res = resolve_text(it, later, llm, as_of, cfg, fy_end_month)  # type: ignore[arg-type]
            except LLMError:
                llm_ok = False
                continue
        if res is not None:
            out[it.id] = res
    return out


def hit_rate(statuses: Sequence[str]) -> float | None:
    met = sum(s == GuidanceStatus.MET for s in statuses)
    partly = sum(s == GuidanceStatus.PARTLY_MET for s in statuses)
    resolved = sum(s in RESOLVED for s in statuses)
    return None if resolved == 0 else round(100.0 * (met + 0.5 * partly) / resolved, 2)


def ledger_summary(items: Sequence[LedgerItem], cfg: LedgerConfig | None = None, fy_end_month: int = 3,
                   as_of: date | None = None) -> dict[str, Any]:
    """Counts, hit rate, per-quarter trend (last ``trend_quarters`` due quarters) and slope."""
    cfg = cfg or LedgerConfig()
    counts = {s.value: sum(it.status == s.value for it in items) for s in GuidanceStatus}
    by_q: dict[date, list[str]] = {}
    for it in items:
        due = it.effective_due(cfg, fy_end_month)
        if due is not None and it.status in RESOLVED:
            by_q.setdefault(due, []).append(it.status)
    quarters = sorted(by_q)[-cfg.trend_quarters:]
    trend = [{"period": period_label(q, "Q", fy_end_month), "period_end": q.isoformat(), "hit_rate": hit_rate(by_q[q]),
              "n": len(by_q[q])} for q in quarters]
    slope = None
    pts = [(i, t["hit_rate"]) for i, t in enumerate(trend) if t["hit_rate"] is not None]
    if len(pts) >= 3:
        mx = sum(x for x, _ in pts) / len(pts)
        my = sum(y for _, y in pts) / len(pts)
        den = sum((x - mx) ** 2 for x, _ in pts)
        slope = round(sum((x - mx) * (y - my) for x, y in pts) / den, 3) if den else None
    resolved_sorted = sorted(
        (it for it in items if it.status in RESOLVED),
        key=lambda it: it.effective_due(cfg, fy_end_month) or date.min,
    )
    last6 = resolved_sorted[-6:]
    return {
        "counts": counts,
        "resolved": sum(counts[s.value] for s in RESOLVED),
        "hit_rate": hit_rate([it.status for it in items]),
        "trend": trend,
        "trend_slope": slope,
        "misses_in_last_6": sum(it.status in (GuidanceStatus.MISSED, GuidanceStatus.DROPPED) for it in last6),
        "numeric_share": round(sum(1 for it in items if it.target_low is not None or it.target_high is not None)
                               / len(items), 3) if items else None,
        "with_due_share": round(sum(1 for it in items if it.due_period_end) / len(items), 3) if items else None,
    }


def hit_rate_metric(isin: str, items: Sequence[LedgerItem], period_end: date, basis: str,
                    cfg: LedgerConfig | None = None, fy_end_month: int = 3) -> MetricRecord:
    s = ledger_summary(items, cfg, fy_end_month)
    reason = "no guidance found" if not items else "no resolved guidance yet"
    return metric(isin, "guidance_hit_rate", s["hit_rate"], period_end, "TTM", basis, "pct", reason,
                  **{k: v for k, v in s.items() if k != "hit_rate"})


# --------------------------------------------------------------------------- database


def load_items(session: Session, company_id: int) -> list[tuple[m.Guidance, LedgerItem]]:
    rows = session.scalars(select(m.Guidance).where(m.Guidance.company_id == company_id).order_by(m.Guidance.made_on))
    return [
        (g, LedgerItem(g.id, g.metric, g.target_text, g.target_low, g.target_high, g.unit, g.due_period_end, g.made_on,
                       g.status, list((g.resolution or {}).get("repeated_in") or []), g.quote))
        for g in rows
    ]


def load_later_docs(session: Session, company_id: int, after: date | None,
                    loader: Callable[[Session, int], list[str]] | None = None) -> list[LaterDoc]:
    """Transcripts / presentations after ``after`` and announcement subjects (as one pseudo document)."""
    from stockintel.analytics.people import announcement_filter
    from stockintel.documents.service import load_document_pages

    stmt = select(m.Document).where(
        m.Document.company_id == company_id, m.Document.doc_type.in_(["transcript", "presentation"]),
        m.Document.parse_status == "parsed",
    )
    out: list[LaterDoc] = []
    for doc in session.scalars(stmt):
        when = (doc.published_at.date() if doc.published_at else None) or doc.period_end
        if when is None or (after and when <= after):
            continue
        try:
            pages = loader(session, doc.id) if loader else [p.text for p in load_document_pages(session, doc.id)[1].pages]
        except (LookupError, OSError) as exc:
            log.info("Later document %s not readable: %s", doc.id, exc)
            continue
        out.append(LaterDoc(doc.id, when, doc.title or doc.doc_type, pages))
    anns = session.execute(
        select(m.Announcement.announced_at, m.Announcement.subject, m.Announcement.category)
        .where(announcement_filter(session, company_id))
        .order_by(m.Announcement.announced_at)
    ).all()
    for at, subject, category in anns:
        d = at.date()
        if after and d <= after:
            continue
        text = " ".join(x for x in (category, subject) if x)
        if text:
            out.append(LaterDoc(None, d, f"announcement {d.isoformat()}", [text]))
    return out


def resolve_company(
    session: Session, company: m.Company, fd: FinData | None, as_of: date, *, llm: LLM | None = None,
    cfg: LedgerConfig | None = None,
) -> dict[str, Any]:
    """Resolve the due guidance of one company and write status / resolution to the guidance table."""
    cfg = cfg or LedgerConfig.load()
    pairs = load_items(session, company.id)
    items = [it for _, it in pairs]
    pending_text = [it for it in items if it.status == "pending" and it.metric not in NUMERIC_METRICS]
    later: list[LaterDoc] = []
    if llm is not None and pending_text:
        first = min((it.made_on for it in pending_text if it.made_on), default=None)
        later = load_later_docs(session, company.id, first)
    res = resolve_items(items, fd, as_of, cfg=cfg, later=later, llm=llm, fy_end_month=company.fy_end_month or 3)
    changed = 0
    for row, it in pairs:
        r = res.get(it.id)
        if r is None:
            continue
        resolution = {**(row.resolution or {}), **r.as_json()}
        resolution.pop("status", None)
        if r.status == GuidanceStatus.PENDING.value:
            row.resolution = {**resolution, "note": r.how}
            continue
        row.status, row.resolved_on, row.resolution = r.status, as_of, resolution
        row.resolution_document_id = r.document_id
        it.status = r.status
        changed += 1
    session.flush()
    return {"resolved_now": changed, **ledger_summary(items, cfg, company.fy_end_month or 3)}
