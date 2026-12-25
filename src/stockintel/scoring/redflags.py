"""Red-flag engine: one function per rule id in ``config/redflags.yaml``.

Each rule reads database rows of one company and returns a ``RuleResult``:

* ``flag``    - the rule is true now; ``evidence`` holds values, dates and sources
* ``clear``   - the data exists and the rule is not true
* ``unknown`` - the data that the rule needs is missing (this is not a flag)

``evaluate_company`` runs all rules; ``apply_results`` opens new flags, refreshes flags that are
still true (``repository.save_flags``) and closes open flags whose rule is now ``clear`` or ``unknown``
(the data no longer supports them). A rule that failed with an error leaves its open flag alone.

Evidence JSON of every flag::

    {"summary": "...", "values": {...}, "dates": [...], "sources": [{"url"|"document_id", "page", "label"}],
     "params": {...}, "rule_version": 1}

Regulatory rows with ``match_status = needs_review`` never give a warning or exclusion; they
give the same rule with severity ``info`` (a person must check the name match).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.config import load_yaml
from stockintel.core.contracts import FlagRecord, MatchStatus, Severity
from stockintel.core.logging import get_logger
from stockintel.core.periods import add_months

log = get_logger(__name__)

RULE_VERSION = 1
FLAG, CLEAR, UNKNOWN = "flag", "clear", "unknown"

# Look-back windows (days) for event rules. Plain constants: they are not tuning parameters.
WINDOW_AUDITOR_DAYS = 3 * 365
WINDOW_DIRECTOR_DAYS = 2 * 365
WINDOW_RATING_DAYS = 365
WINDOW_RATING_STATE_DAYS = 2 * 365
WINDOW_SEBI_FRAUD_DAYS = 5 * 365
WINDOW_SEBI_OTHER_DAYS = 3 * 365
WINDOW_EXCHANGE_FINE_DAYS = 2 * 365
WINDOW_IBBI_DAYS = 3 * 365
SURVEILLANCE_MAX_AGE_DAYS = 14
SURVEILLANCE_MEASURES = ("ASM_LT", "ASM_ST", "GSM", "ESM")
FINANCIAL_TEMPLATES = ("bank", "nbfc", "insurance")

SEBI_FRAUD_RX = re.compile(
    r"fraud|manipulat|\bpfutp\b|unfair trade practice|front[- ]?running|insider trading|diversion of funds"
    r"|siphon|misutili[sz]|mis-?statement|price rigging|circular trading|synchronised trad|pump",
    re.I,
)


# --------------------------------------------------------------------------- results


@dataclass
class RuleResult:
    status: str  # flag | clear | unknown
    evidence: dict[str, Any] = field(default_factory=dict)
    severity: str | None = None  # override of the configured severity (for example info for needs_review)
    note: str = ""

    @property
    def is_flag(self) -> bool:
        return self.status == FLAG


def flag(summary: str, *, values: dict[str, Any] | None = None, dates: Iterable[Any] = (),
         sources: Iterable[dict[str, Any]] = (), severity: str | None = None, **extra: Any) -> RuleResult:
    ev = {
        "summary": summary,
        "values": _jsonable(values or {}),
        "dates": sorted({_iso(d) for d in dates if d is not None}),
        "sources": [s for s in sources if s],
        "rule_version": RULE_VERSION,
        **_jsonable(extra),
    }
    return RuleResult(FLAG, ev, severity)


def clear(note: str = "", **values: Any) -> RuleResult:
    return RuleResult(CLEAR, {"note": note, "values": _jsonable(values)} if (note or values) else {}, note=note)


def unknown(note: str) -> RuleResult:
    return RuleResult(UNKNOWN, {"note": note}, note=note)


def _iso(d: Any) -> str:
    if isinstance(d, datetime):
        return d.date().isoformat()
    if isinstance(d, date):
        return d.isoformat()
    return str(d)


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple | set):
        return [_jsonable(x) for x in v]
    if isinstance(v, date | datetime):
        return _iso(v)
    if isinstance(v, float):
        return round(v, 4)
    if hasattr(v, "is_finite"):  # Decimal
        return float(v)
    return v


# --------------------------------------------------------------------------- context (data access, cached)


class RuleContext:
    """Data of one company, loaded lazily and cached for all rules."""

    def __init__(self, session: Session, company: m.Company, as_of: date, global_cache: dict | None = None):
        self.session = session
        self.company = company
        self.as_of = as_of
        self._cache: dict[str, Any] = {}
        self.g = global_cache if global_cache is not None else {}
        self.params: dict[str, Any] = {}

    def _memo(self, key: str, fn: Callable[[], Any]) -> Any:
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]

    def _gmemo(self, key: str, fn: Callable[[], Any]) -> Any:
        if key not in self.g:
            self.g[key] = fn()
        return self.g[key]

    def since(self, days: int) -> date:
        return self.as_of - timedelta(days=days)

    @property
    def is_financial(self) -> bool:
        """Bank / NBFC / insurer: by accounting template, else by the NSE sector (template can be stale)."""
        if (self.company.accounting_template or "corporate") in FINANCIAL_TEMPLATES:
            return True
        return (self.company.industry_sector or "").strip().lower() == "financial services"

    # ------------------------------------------------------------------ announcements
    def announcements(self) -> list[dict[str, Any]]:
        def load() -> list[dict[str, Any]]:
            from stockintel.markets.india.announcement_rules import classify_announcement

            A = m.Announcement
            rows = self.session.execute(
                select(A).where(A.company_id == self.company.id,
                                A.announced_at <= datetime.combine(self.as_of, datetime.max.time(), UTC))
                .order_by(A.announced_at.desc())
            ).scalars().all()
            out = []
            for a in rows:
                tags = list(a.classified_tags or [])
                if not tags:
                    try:
                        _, _, tags = classify_announcement(a)
                    except Exception:  # classification must not stop the red-flag run
                        tags = []
                out.append({
                    "id": a.id, "date": a.announced_at.date(), "exchange": a.exchange,
                    "text": " ".join(x for x in (a.category, a.subcategory, a.subject, a.body) if x),
                    "subject": a.subject or a.category or "", "tags": set(tags), "url": a.attachment_url,
                    "document_id": a.document_id,
                })
            return out
        return self._memo("ann", load)

    def has_announcements(self) -> bool:
        return bool(self.announcements())

    def document_text(self, document_id: int | None, max_pages: int = 6) -> str:
        """Parsed text of a (small) document, '' when it is not parsed."""
        if not document_id:
            return ""
        doc = self.session.get(m.Document, document_id)
        if doc is None or not doc.text_path:
            return ""
        try:
            from stockintel.core.storage import Storage

            return "\n".join(Storage.load_pages(doc.text_path)[:max_pages])
        except Exception:
            return ""

    # ------------------------------------------------------------------ ratings, regulatory, surveillance
    def ratings(self) -> list[m.RatingAction]:
        R = m.RatingAction
        return self._memo("ratings", lambda: list(self.session.execute(
            select(R).where(R.company_id == self.company.id, R.action_date <= self.as_of)
            .order_by(R.action_date.desc(), R.id.desc())).scalars()))

    def person_ids(self) -> list[int]:
        CR = m.CompanyRole
        return self._memo("persons", lambda: [r for (r,) in self.session.execute(
            select(CR.person_id).where(CR.company_id == self.company.id))])

    def regulatory(self) -> list[m.RegulatoryAction]:
        A = m.RegulatoryAction
        pids = self.person_ids()
        cond = A.company_id == self.company.id
        if pids:
            cond = or_(cond, A.person_id.in_(pids))
        return self._memo("reg", lambda: list(self.session.execute(
            select(A).where(cond, A.match_status != MatchStatus.REJECTED.value)
            .order_by(A.order_date.desc().nulls_last())).scalars()))

    def regulator_has_data(self, regulator: str) -> bool:
        A = m.RegulatoryAction
        return self._gmemo(f"reg:{regulator}", lambda: self.session.execute(
            select(func.count()).select_from(A).where(A.regulator == regulator)).scalar_one() > 0)

    def surveillance_latest(self) -> dict[str, date]:
        """exchange -> latest list date (all companies)."""
        S = m.SurveillanceStatus
        return self._gmemo("surv_latest", lambda: dict(self.session.execute(
            select(S.exchange, func.max(S.as_of)).where(S.as_of <= self.as_of).group_by(S.exchange)).all()))

    def surveillance(self) -> list[m.SurveillanceStatus]:
        S = m.SurveillanceStatus
        latest = self.surveillance_latest()
        rows = self._memo("surv", lambda: list(self.session.execute(
            select(S).where(S.company_id == self.company.id, S.as_of <= self.as_of)).scalars()))
        return [r for r in rows if latest.get(r.exchange) == r.as_of and (r.end_date is None or r.end_date >= self.as_of)]

    # ------------------------------------------------------------------ numbers
    def fin(self):
        def load():
            from stockintel.analytics.fin_service import load_inputs
            from stockintel.analytics.timeseries import FinData, facts_to_frame

            facts = [f for f in load_inputs(self.session, self.company)["facts"] if f["period_end"] <= self.as_of]
            if not facts:
                return None
            fd = FinData(facts_to_frame(facts), template=self.company.accounting_template or "corporate",
                         fy_end_month=self.company.fy_end_month or 3)
            return None if fd.empty else fd
        return self._memo("fin", load)

    def metric(self, name: str) -> m.MetricValue | None:
        """Latest row of a metric (by period end, not after as_of)."""
        def load() -> dict[str, m.MetricValue]:
            M = m.MetricValue
            out: dict[str, m.MetricValue] = {}
            for r in self.session.execute(
                select(M).where(M.company_id == self.company.id, M.period_end <= self.as_of + timedelta(days=1))
                .order_by(M.period_end)
            ).scalars():
                out[r.metric] = r
            return out
        return self._memo("metrics", load).get(name)

    def raw_facts(self, line_item: str) -> list[m.FinancialFact]:
        F = m.FinancialFact
        return list(self.session.execute(
            select(F).where(F.company_id == self.company.id, F.line_item == line_item, F.period_end <= self.as_of)
            .order_by(F.period_end)).scalars())

    def extracted(self, module: str, keys: Iterable[str] | None = None) -> list[m.ExtractedFact]:
        E = m.ExtractedFact
        stmt = select(E).where(E.company_id == self.company.id, E.module == module, E.validated.is_(True))
        if keys is not None:
            stmt = stmt.where(E.key.in_(list(keys)))
        return list(self.session.execute(stmt.order_by(E.period_end.desc().nulls_last(), E.id.desc())).scalars())

    def pledges(self) -> list[m.PledgeSnapshot]:
        P = m.PledgeSnapshot
        return self._memo("pledges", lambda: list(self.session.execute(
            select(P).where(P.company_id == self.company.id, P.as_of <= self.as_of).order_by(P.as_of)).scalars()))

    def promoter_shareholding(self) -> list[m.Shareholding]:
        S = m.Shareholding
        return self._memo("shp", lambda: list(self.session.execute(
            select(S).where(S.company_id == self.company.id, S.category == "promoter", S.period_end <= self.as_of)
            .order_by(S.period_end)).scalars()))

    def guidance(self) -> list[m.Guidance]:
        G = m.Guidance
        return self._memo("guidance", lambda: list(self.session.execute(
            select(G).where(G.company_id == self.company.id).order_by(G.due_period_end.desc().nulls_last())).scalars()))

    def expected_events(self) -> list[m.ExpectedEvent]:
        E = m.ExpectedEvent
        return self._memo("events", lambda: list(self.session.execute(
            select(E).where(E.company_id == self.company.id)).scalars()))

    def roles(self) -> list[m.CompanyRole]:
        CR = m.CompanyRole
        return self._memo("roles", lambda: list(self.session.execute(
            select(CR).where(CR.company_id == self.company.id)).scalars()))


def _ann_source(a: dict[str, Any]) -> dict[str, Any]:
    src: dict[str, Any] = {"label": f"{a['exchange']} announcement {a['date'].isoformat()}: {a['subject'][:160]}"}
    if a.get("url"):
        src["url"] = a["url"]
    if a.get("document_id"):
        src["document_id"] = a["document_id"]
    src["announcement_id"] = a["id"]
    return src


def _dedupe_by_day(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """NSE and BSE carry the same event: keep one item per day."""
    seen: set[date] = set()
    out = []
    for a in items:
        if a["date"] in seen:
            continue
        seen.add(a["date"])
        out.append(a)
    return out


def _fact_source(f: m.ExtractedFact) -> dict[str, Any]:
    return {"document_id": f.document_id, "page": f.page, "quote": (f.quote or "")[:300], "label": f"{f.module}.{f.key}"}


# --------------------------------------------------------------------------- rules: exclusion

RULES: dict[str, Callable[[RuleContext], RuleResult]] = {}


def rule(rule_id: str) -> Callable[[Callable[[RuleContext], RuleResult]], Callable[[RuleContext], RuleResult]]:
    def deco(fn: Callable[[RuleContext], RuleResult]) -> Callable[[RuleContext], RuleResult]:
        RULES[rule_id] = fn
        return fn
    return deco


@rule("auditor_resigned_with_concerns")
def auditor_resigned_with_concerns(ctx: RuleContext) -> RuleResult:
    from stockintel.markets.india.exchange_actions import parse_auditor_resignation

    if not ctx.has_announcements():
        return unknown("no announcements for this company")
    since = ctx.since(WINDOW_AUDITOR_DAYS)
    hits, unread = [], []
    for a in ctx.announcements():
        if a["date"] < since:
            continue
        text = a["text"]
        parsed = parse_auditor_resignation(text)
        if "auditor_resignation" not in a["tags"] and not parsed.is_auditor_resignation:
            continue
        if not re.search(r"statutory|auditors? of the company|joint auditor", text, re.I) and re.search(
                r"secretarial|internal|cost auditor", text, re.I):
            continue  # not the statutory auditor
        full = text + "\n" + ctx.document_text(a.get("document_id"))
        parsed = parse_auditor_resignation(full)
        if parsed.with_concerns:
            hits.append((a, parsed))
        elif not parsed.benign_reason and not parsed.states_no_concern:
            unread.append(a)
    if hits:
        a, p = hits[0]
        return flag(f"Statutory auditor resigned on {a['date']:%d %b %Y}; concerns in the text: {', '.join(p.concerns)}",
                    values={"concerns": p.concerns, "resignations": len(hits)},
                    dates=[h[0]["date"] for h in hits], sources=[_ann_source(h[0]) for h in hits])
    if unread:
        res = flag("Statutory auditor resigned; the reason is not read yet (letter not parsed)",
                   values={"resignations": len(unread)}, dates=[a["date"] for a in unread],
                   sources=[_ann_source(a) for a in unread], severity=Severity.INFO.value)
        res.evidence["title"] = "Statutory auditor resigned (reason not read yet)"
        return res
    return clear("no statutory-auditor resignation with concerns in the window")


def _grade(rating: str | None) -> str | None:
    if not rating:
        return None
    from stockintel.markets.india.cra.parse import parse_rating_text

    try:
        return parse_rating_text(rating).grade
    except Exception:
        return None


def _current_ratings(ctx: RuleContext) -> list[m.RatingAction]:
    """Latest action per (agency, instrument) inside the rating-state window, withdrawn ones removed."""
    since = ctx.since(WINDOW_RATING_STATE_DAYS)
    latest: dict[tuple[str, str], m.RatingAction] = {}
    for r in ctx.ratings():  # newest first
        key = (r.agency, (r.instrument or "").strip().lower())
        if key not in latest:
            latest[key] = r
    return [r for r in latest.values() if r.action_date >= since and r.action not in ("withdrawn",)]


def _rating_source(r: m.RatingAction) -> dict[str, Any]:
    src: dict[str, Any] = {"label": f"{r.agency} {r.rating or ''} {r.action} {r.action_date}".strip()}
    if r.rationale_url:
        src["url"] = r.rationale_url
    if r.document_id:
        src["document_id"] = r.document_id
    return src


@rule("credit_rating_default")
def credit_rating_default(ctx: RuleContext) -> RuleResult:
    if not ctx.ratings():
        return unknown("no rating actions")
    defaults = [r for r in _current_ratings(ctx) if _grade(r.rating) == "D"]
    if defaults:
        return flag(f"{len(defaults)} current rating(s) in default grade D",
                    values={"ratings": [f"{r.agency}: {r.rating}" for r in defaults]},
                    dates=[r.action_date for r in defaults], sources=[_rating_source(r) for r in defaults])
    return clear("no current rating in grade D")


def _reg_split(rows: list[m.RegulatoryAction]) -> tuple[list[m.RegulatoryAction], list[m.RegulatoryAction]]:
    conf = [r for r in rows if r.match_status == MatchStatus.CONFIRMED.value]
    review = [r for r in rows if r.match_status == MatchStatus.NEEDS_REVIEW.value]
    return conf, review


def _reg_source(r: m.RegulatoryAction) -> dict[str, Any]:
    src: dict[str, Any] = {"label": f"{r.regulator} {r.action_type} {r.order_date or ''}: {r.title[:160]}",
                           "match_status": r.match_status}
    if r.url:
        src["url"] = r.url
    if r.document_id:
        src["document_id"] = r.document_id
    return src


def _reg_result(conf: list[m.RegulatoryAction], review: list[m.RegulatoryAction], what: str,
                severity_conf: str | None = None) -> RuleResult | None:
    rows = conf or review
    if not rows:
        return None
    amounts = [float(r.amount) for r in rows if r.amount is not None]
    return flag(
        f"{len(rows)} {what}" + ("" if conf else " (name match needs review)"),
        values={"count": len(rows), "total_amount_inr": sum(amounts) if amounts else None,
                "titles": [r.title[:200] for r in rows[:10]]},
        dates=[r.order_date for r in rows], sources=[_reg_source(r) for r in rows[:10]],
        severity=severity_conf if conf else Severity.INFO.value,
    )


@rule("sebi_fraud_order_promoter")
def sebi_fraud_order_promoter(ctx: RuleContext) -> RuleResult:
    if not ctx.regulator_has_data("SEBI"):
        return unknown("no SEBI orders collected yet")
    since = ctx.since(WINDOW_SEBI_FRAUD_DAYS)
    rows = [r for r in ctx.regulatory() if r.regulator == "SEBI" and SEBI_FRAUD_RX.search(r.title or "")
            and (r.order_date is None or r.order_date >= since)]
    res = _reg_result(*_reg_split(rows), "SEBI order(s) for fraud or market manipulation")
    return res or clear("no SEBI fraud or manipulation order in the window")


@rule("going_concern_doubt")
def going_concern_doubt(ctx: RuleContext) -> RuleResult:
    facts = ctx.extracted("audit")
    if not facts:
        return unknown("no audit facts extracted yet")
    latest = max((f.period_end for f in facts if f.period_end), default=None)
    current = [f for f in facts if f.period_end == latest] if latest else facts
    hits = [f for f in current if f.key == "going_concern"]
    if hits:
        return flag("Auditor reports material uncertainty about going concern",
                    values={"basis": [(f.value or {}).get("basis") for f in hits],
                            "summary": [(f.value or {}).get("summary") for f in hits]},
                    dates=[latest], sources=[_fact_source(f) for f in hits])
    return clear("no going-concern matter in the latest audit report", period_end=latest)


@rule("under_insolvency")
def under_insolvency(ctx: RuleContext) -> RuleResult:
    ibc = [s for s in ctx.surveillance() if s.measure == "IBC"]
    if ibc:
        return flag("Stock is on the exchange list of companies under IBC",
                    values={"measure": "IBC", "exchange": ibc[0].exchange},
                    dates=[s.as_of for s in ibc], sources=[{"label": f"{s.exchange} IBC list {s.as_of}"} for s in ibc])
    rows = [r for r in ctx.regulatory() if r.regulator == "IBBI" and r.action_type == "insolvency"
            and (r.order_date is None or r.order_date >= ctx.since(WINDOW_IBBI_DAYS))]
    res = _reg_result(*_reg_split(rows), "IBBI insolvency record(s)")
    if res:
        return res
    ann = [a for a in ctx.announcements() if "insolvency" in a["tags"] and a["date"] >= ctx.since(365)
           and re.search(r"admit|commencement of (the )?(corporate insolvency|cirp)|liquidation order", a["text"], re.I)]
    if ann:
        return flag("Announcement about an insolvency process (check if it is against the company)",
                    dates=[a["date"] for a in ann], sources=[_ann_source(a) for a in ann[:5]],
                    severity=Severity.INFO.value)
    if not ctx.surveillance_latest() and not ctx.regulator_has_data("IBBI"):
        return unknown("no IBC list and no IBBI data")
    return clear("not on the IBC list and no confirmed IBBI record")


# --------------------------------------------------------------------------- rules: warnings


def _pledge_series(ctx: RuleContext) -> list[tuple[date, float]]:
    pts = [(p.as_of, p.pledged_pct_of_promoter) for p in ctx.pledges() if p.pledged_pct_of_promoter is not None]
    if not pts:
        pts = [(s.period_end, s.pledged_pct) for s in ctx.promoter_shareholding() if s.pledged_pct is not None]
    return sorted(pts)


@rule("promoter_pledge_high")
def promoter_pledge_high(ctx: RuleContext) -> RuleResult:
    pts = _pledge_series(ctx)
    if not pts:
        return unknown("no pledge data")
    d, v = pts[-1]
    lim = float(ctx.params.get("pledged_pct_of_promoter_min", 25))
    if v >= lim:
        return flag(f"{v:.2f}% of promoter shares are pledged (limit {lim:g}%)",
                    values={"pledged_pct_of_promoter": v, "threshold": lim}, dates=[d],
                    sources=[{"label": f"Shareholding pattern / pledge data {d}"}])
    return clear(pledged_pct_of_promoter=v, as_of=d)


@rule("promoter_pledge_rising")
def promoter_pledge_rising(ctx: RuleContext) -> RuleResult:
    pts = _pledge_series(ctx)
    n = int(ctx.params.get("quarters", 2))
    if len(pts) < n + 1:
        return unknown(f"needs {n + 1} pledge data points, have {len(pts)}")
    tail = pts[-(n + 1):]
    rising = all(b[1] > a[1] for a, b in zip(tail, tail[1:], strict=False))
    if rising:
        return flag(f"Promoter pledge rose in each of the last {n} quarters: "
                    + " -> ".join(f"{v:.2f}%" for _, v in tail),
                    values={"series": [{"date": d, "pledged_pct_of_promoter": v} for d, v in tail]},
                    dates=[d for d, _ in tail], sources=[{"label": "Shareholding pattern (pledge)"}])
    return clear(series=[v for _, v in tail])


@rule("cfo_far_below_pat")
def cfo_far_below_pat(ctx: RuleContext) -> RuleResult:
    if ctx.is_financial:
        return unknown("not applicable for banks, NBFCs and insurers")
    fd = ctx.fin()
    if fd is None:
        return unknown("no financial facts")
    years = int(ctx.params.get("years", 3))
    max_ratio = float(ctx.params.get("max_ratio", 0.5))
    ends = [e for e in fd.fy_ends("pat") if fd.fy("cash_from_operations", e).value is not None]
    if len(ends) < years:
        return unknown(f"needs {years} fiscal years with PAT and CFO, have {len(ends)}")
    rows = []
    for e in ends[-years:]:
        pat, cfo = fd.fy("pat", e).value, fd.fy("cash_from_operations", e).value
        rows.append({"fy_end": e, "pat": pat, "cfo": cfo, "cfo_to_pat": (cfo / pat) if pat else None})
    if all(r["pat"] and r["pat"] > 0 and r["cfo_to_pat"] is not None and r["cfo_to_pat"] < max_ratio for r in rows):
        return flag(f"Operating cash flow was below {max_ratio:g} x profit in each of the last {years} years",
                    values={"years": rows, "max_ratio": max_ratio, "basis": fd.basis},
                    dates=[r["fy_end"] for r in rows], sources=[{"label": "XBRL financial results (cash flow, P&L)"}])
    return clear(years=rows)


def _receivables(fd: Any, end: date) -> float | None:
    cur = fd.bs("trade_receivables", end)
    if cur is None:
        return None
    return cur + (fd.bs("trade_receivables_non_current", end) or 0.0)


@rule("receivables_outgrow_sales")
def receivables_outgrow_sales(ctx: RuleContext) -> RuleResult:
    from stockintel.analytics.timeseries import growth

    if ctx.is_financial:
        return unknown("not applicable for banks, NBFCs and insurers")
    fd = ctx.fin()
    if fd is None:
        return unknown("no financial facts")
    years = int(ctx.params.get("years", 2))
    gap = float(ctx.params.get("gap_pct", 15))
    window = None
    for span in (years, 1):  # full window; else a 1-year check on the latest balance sheets
        for end in reversed(fd.bs_dates("trade_receivables")):
            start = add_months(end, -12 * span)
            r1, r0 = _receivables(fd, end), _receivables(fd, start)
            s1, s0 = fd.ttm("revenue", end).value, fd.ttm("revenue", start).value
            if None not in (r1, r0, s1, s0):
                window = (span, start, end, r0, r1, s0, s1)
                break
        if window:
            break
    if window is None:
        return unknown("needs receivables and revenue at two balance-sheet dates")
    span, start, end, r0, r1, s0, s1 = window
    rg, sg = growth(r1, r0)[0], growth(s1, s0)[0]
    if rg is None or sg is None:
        return unknown("growth not defined (zero base)")
    vals = {"window_years": span, "receivables_start": r0, "receivables_end": r1, "revenue_ttm_start": s0,
            "revenue_ttm_end": s1, "receivable_growth_pct": rg, "sales_growth_pct": sg, "gap_pct": gap,
            "basis": fd.basis}
    if rg - sg > gap:
        return flag(f"Receivables grew {rg:.1f}% while sales grew {sg:.1f}% ({start} to {end})",
                    values=vals, dates=[start, end], sources=[{"label": "XBRL balance sheet and P&L"}])
    return clear(**vals)


@rule("surveillance_entry")
def surveillance_entry(ctx: RuleContext) -> RuleResult:
    latest = ctx.surveillance_latest()
    if not latest or max(latest.values()) < ctx.since(SURVEILLANCE_MAX_AGE_DAYS):
        return unknown("no current surveillance lists")
    rows = [s for s in ctx.surveillance() if s.measure in SURVEILLANCE_MEASURES]
    if rows:
        return flag("On surveillance list: " + ", ".join(f"{s.exchange} {s.measure}{' stage ' + s.stage if s.stage else ''}"
                                                          for s in rows),
                    values={"measures": [{"exchange": s.exchange, "measure": s.measure, "stage": s.stage,
                                          "start_date": s.start_date} for s in rows]},
                    dates=[s.as_of for s in rows], sources=[{"label": f"{s.exchange} {s.measure} list {s.as_of}"}
                                                            for s in rows])
    return clear("not on ASM / GSM / ESM lists")


STATUTORY_EVENTS = ("results", "shareholding", "governance", "annual_report")
LATE_GRACE_DAYS = 1


@rule("late_filings")
def late_filings(ctx: RuleContext) -> RuleResult:
    """Late = the calendar marked the filing ``overdue``, or the filed document was published after the due
    date. ``received_at`` is not used: on back-filled data it is the collection time, not the filing time."""
    limit = int(ctx.params.get("count_in_8_quarters", 2))
    since = ctx.since(2 * 365)
    events = [e for e in ctx.expected_events() if e.event_type in STATUTORY_EVENTS and e.due_date
              and since <= e.due_date <= ctx.as_of]
    tracked = [e for e in events if e.status in ("overdue", "received", "processed")]
    delays = _dedupe_by_day([a for a in ctx.announcements() if "results_delay" in a["tags"] and a["date"] >= since])
    if not tracked and not delays:
        return unknown("filing calendar has no tracked statutory filings for this company")
    late = []
    for e in tracked:
        published = None
        if e.document_id:
            doc = ctx.session.get(m.Document, e.document_id)
            published = doc.published_at.date() if doc is not None and doc.published_at else None
        if e.status == "overdue" or (published and published > e.due_date + timedelta(days=LATE_GRACE_DAYS)):
            late.append({"event_type": e.event_type, "period_end": e.period_end, "due_date": e.due_date,
                         "published": published, "status": e.status})
    count = len(late) + len(delays)
    if count >= limit:
        return flag(f"{count} late or overdue statutory filings in the last 8 quarters",
                    values={"late": late, "delay_announcements": len(delays), "threshold": limit},
                    dates=[x["due_date"] for x in late] + [a["date"] for a in delays],
                    sources=[_ann_source(a) for a in delays[:5]] or [{"label": "Filing calendar (expected_event)"}])
    return clear(late=count, tracked=len(tracked))


_INDEPENDENT_RX = re.compile(r"(?<!non-)(?<!non )(?<!non)independent\s+director", re.I)
_RESIGN_RX = re.compile(r"resign\w*|cessation|vacat\w+|step(?:ped|s)? down", re.I)
_TERM_END_RX = re.compile(r"complet\w+ of (his |her |the )?(second )?(tenure|term)|end of (his |her |the )?term"
                          r"|retire\w*|superannuat\w*|demise|death", re.I)


@rule("independent_director_resignation")
def independent_director_resignation(ctx: RuleContext) -> RuleResult:
    since = ctx.since(WINDOW_DIRECTOR_DAYS)
    hits = [a for a in ctx.announcements() if a["date"] >= since
            and not _TERM_END_RX.search(a["text"] + " " + (a.get("url") or "").replace("_", " "))
            and _INDEPENDENT_RX.search(a["text"]) and _RESIGN_RX.search(a["text"])]
    roles = [r for r in ctx.roles() if r.role == "independent_director" and r.end_date and r.end_date >= since
             and r.end_reason and _RESIGN_RX.search(r.end_reason) and not _TERM_END_RX.search(r.end_reason)]
    if not ctx.has_announcements() and not ctx.roles():
        return unknown("no announcements and no director data")
    hits = _dedupe_by_day(hits)
    if hits or roles:
        return flag(f"{len(hits) + len(roles)} independent-director resignation(s) before end of term",
                    values={"announcements": len(hits), "roles": [r.end_reason for r in roles]},
                    dates=[a["date"] for a in hits] + [r.end_date for r in roles],
                    sources=[_ann_source(a) for a in hits[:5]])
    return clear("no independent-director resignation in the window")


_CFO_CS_RX = re.compile(r"chief financial officer|\bcfo\b|company secretary|compliance officer", re.I)


@rule("cfo_or_cs_churn")
def cfo_or_cs_churn(ctx: RuleContext) -> RuleResult:
    limit = int(ctx.params.get("changes_in_3_years", 2))
    since = ctx.since(3 * 365)
    ann = _dedupe_by_day([a for a in ctx.announcements() if a["date"] >= since
                          and not _TERM_END_RX.search(a["text"] + " " + (a.get("url") or "").replace("_", " "))
                          and (_CFO_CS_RX.search(a["text"]) or a["tags"] & {"cfo_change", "cs_change"})
                          and _RESIGN_RX.search(a["text"])])
    roles = [r for r in ctx.roles() if r.role in ("cfo", "cs", "company_secretary") and r.end_date
             and r.end_date >= since]
    if not ctx.has_announcements() and not ctx.roles():
        return unknown("no announcements and no KMP data")
    n = max(len(ann), len(roles))
    if n >= limit:
        return flag(f"{n} CFO / company-secretary departures in 3 years",
                    values={"departures": n, "threshold": limit},
                    dates=[a["date"] for a in ann] + [r.end_date for r in roles],
                    sources=[_ann_source(a) for a in ann[:5]])
    return clear(departures=n)


@rule("rating_downgrade")
def rating_downgrade(ctx: RuleContext) -> RuleResult:
    if not ctx.ratings():
        return unknown("no rating actions")
    since = ctx.since(WINDOW_RATING_DAYS)
    down = [r for r in ctx.ratings() if r.action_date >= since and r.action == "downgraded"]
    neg = [r for r in _current_ratings(ctx) if r.action_date >= since and (
        (r.outlook or "").lower() == "negative" or "negative" in (r.watch or "").lower())]
    rows = down + [r for r in neg if r not in down]
    if rows:
        return flag(f"{len(down)} downgrade(s) and {len(neg)} negative outlook / watch in the last 12 months",
                    values={"actions": [{"agency": r.agency, "rating": r.rating, "action": r.action,
                                         "outlook": r.outlook, "watch": r.watch, "date": r.action_date} for r in rows]},
                    dates=[r.action_date for r in rows], sources=[_rating_source(r) for r in rows[:10]])
    return clear("no downgrade or negative outlook in 12 months")


@rule("issuer_not_cooperating")
def issuer_not_cooperating(ctx: RuleContext) -> RuleResult:
    if not ctx.ratings():
        return unknown("no rating actions")
    since = ctx.since(WINDOW_RATING_DAYS)
    rows = [r for r in ctx.ratings() if r.action_date >= since and (
        r.issuer_not_cooperating or re.search(r"\bINC\b|not\s+co-?operating", r.rating or ""))]
    if rows:
        return flag(f"{rows[0].agency} marked the issuer as not cooperating ({rows[0].action_date})",
                    values={"agencies": sorted({r.agency for r in rows})},
                    dates=[r.action_date for r in rows], sources=[_rating_source(r) for r in rows[:10]])
    return clear("no 'issuer not cooperating' in 12 months")


_SERIOUS_CARO = re.compile(r"\((?:ix\)\s*\(a|xi\)\s*\([ab]|xix)\)", re.I)  # default, fraud, ability to pay


@rule("auditor_qualification")
def auditor_qualification(ctx: RuleContext) -> RuleResult:
    facts = ctx.extracted("audit")
    if not facts:
        return unknown("no audit facts extracted yet")
    latest = max((f.period_end for f in facts if f.period_end), default=None)
    current = [f for f in facts if f.period_end == latest] if latest else facts
    modified = [f for f in current if f.key == "qualification" or (
        f.key == "opinion" and (f.value or {}).get("opinion_type") in ("qualified", "adverse", "disclaimer"))]
    caro = [f for f in current if f.key == "caro_adverse_remark"]
    # Most reports have a small CARO remark (title deeds, a short delay, a subsidiary): information, not a warning.
    serious = [f for f in caro if (f.value or {}).get("basis") == "standalone"
               and _SERIOUS_CARO.search((f.value or {}).get("caro_clause") or "")]
    hits = modified + serious + [f for f in caro if f not in serious]
    if hits:
        types = sorted({(f.value or {}).get("opinion_type") for f in modified if f.key == "opinion"})
        parts = [f"modified audit opinion ({', '.join(types)})" if types else "audit qualification"] if modified else []
        if serious:
            parts.append(f"{len(serious)} serious CARO remark(s): loan default, fraud or ability to pay liabilities")
        if len(caro) > len(serious):
            parts.append(f"{len(caro) - len(serious)} other CARO remark(s)")
        res = flag("; ".join(parts) + " in the latest audit report",
                   values={"items": [{"key": f.key, **(f.value or {})} for f in hits[:10]]},
                   dates=[latest], sources=[_fact_source(f) for f in hits[:10]],
                   severity=None if modified or serious else Severity.INFO.value)
        if not modified:  # the opinion itself is clean
            res.evidence["title"] = f"{'Serious' if serious else 'Smaller'} remarks in the audit report (CARO)"
        return res
    return clear("unmodified opinion, no adverse CARO remark", period_end=latest)


def _own_subsidiary(relationship: str | None) -> bool:
    """'Subsidiary', 'Wholly owned subsidiary', 'Step-down subsidiary' -> True; 'Fellow subsidiary' -> False."""
    low = (relationship or "").lower().replace("susbsidiary", "subsidiary").replace("subsidary", "subsidiary")
    return "subsidiar" in low and "fellow" not in low and "holding" not in low


def _party(name: str | None) -> str:
    """Counterparty name for comparison: without the row number, "The" and the legal form."""
    low = re.sub(r"\s*#\d+$", "", (name or "").lower().strip())
    return " ".join(w for w in re.sub(r"[^a-z0-9]+", " ", low).split()
                    if w not in ("the", "ltd", "limited", "company", "co", "private", "pvt", "inc", "llc"))


@rule("high_related_party_transactions")
def high_related_party_transactions(ctx: RuleContext) -> RuleResult:
    from stockintel.analytics.timeseries import FinData

    rows = ctx.raw_facts("raw:AmountOfRelatedPartyTransactionDuringTheReportingPeriod")
    if not rows:
        return unknown("no related-party disclosure data")
    end = rows[-1].period_end
    latest = [r for r in rows if r.period_end == end and r.value is not None]
    basis = latest[0].basis if latest else "standalone"
    same = [r for r in latest if r.basis == basis]
    # The filing has one total row (no dimension) plus one row per transaction.
    # Use the total when it is there; adding both counts everything twice.
    totals = [r for r in same if not r.dimension]
    items = [r for r in same if r.dimension]
    typed = [r for r in items if (r.meta or {}).get("rpt_relationship")]
    if typed:
        # The filing also lists deals between a subsidiary and this company ("Parent": our own name), and one
        # subsidiary can have two relationship labels. Both are inside the group.
        own = {_party(ctx.company.name)} | {_party(r.dimension) for r in items
                                            if _own_subsidiary((r.meta or {}).get("rpt_relationship"))}
        # Deals with the company's own subsidiaries cancel out in the consolidated accounts: leave them out.
        # Fellow subsidiaries, promoters, directors, associates stay in.
        items = [r for r in items if _party(r.dimension) not in own]
        total, source = sum(float(r.value) for r in items), "sum of transactions without own subsidiaries"
    elif totals:
        total, source = float(totals[0].value), "reported total"
    else:
        total, source = sum(float(r.value) for r in items), "sum of transactions"
    biggest = sorted(items, key=lambda r: float(r.value), reverse=True)[:3]
    fd = ctx.fin()
    if fd is None:
        return unknown("no revenue data")
    if fd.basis != basis:
        from stockintel.analytics.fin_service import load_inputs
        from stockintel.analytics.timeseries import facts_to_frame

        fd = FinData(facts_to_frame(load_inputs(ctx.session, ctx.company)["facts"]), basis=basis,
                     template=ctx.company.accounting_template or "corporate")
    from stockintel.core.periods import previous_quarter_end

    q1, q0 = fd.quarter("revenue", end).value, fd.quarter("revenue", previous_quarter_end(end)).value
    if q1 is None or q0 is None or q1 + q0 <= 0:
        return unknown(f"no half-year revenue for {end}")
    rev = q1 + q0
    pct = total / rev * 100.0
    lim = float(ctx.params.get("pct_of_revenue_min", 10))
    vals = {"rpt_amount_inr": total, "half_year_revenue_inr": rev, "pct_of_revenue": pct, "threshold": lim,
            "period_end": end, "basis": basis, "transactions": len(items),
            "total_source": source,
            "largest": [{"counterparty": r.dimension, "amount_inr": float(r.value),
                         **{k: v for k, v in (r.meta or {}).items() if k.startswith("rpt_")}} for r in biggest]}
    if pct >= lim:
        sev = Severity.INFO.value if ctx.is_financial else None
        note = " (lender: amounts include loans and treasury flows)" if ctx.is_financial else ""
        return flag(f"Related-party transactions are {pct:.1f}% of half-year revenue{note}", values=vals, dates=[end],
                    sources=[{"label": f"Related-party disclosure XBRL, half year to {end}"}], severity=sev)
    return clear(**vals)


def _num_from_value(v: dict[str, Any]) -> float | None:
    for k in ("amount_inr", "value_inr", "amount", "value"):
        x = (v or {}).get(k)
        if isinstance(x, int | float):
            return float(x)
    return None


@rule("high_contingent_liabilities")
def high_contingent_liabilities(ctx: RuleContext) -> RuleResult:
    amount, src, when = None, None, None
    rows = ctx.raw_facts("contingent_liabilities")
    if rows and rows[-1].value is not None:
        amount, when = float(rows[-1].value), rows[-1].period_end
        src = {"label": f"XBRL contingent liabilities {when}"}
    else:
        for f in ctx.session.execute(select(m.ExtractedFact).where(
                m.ExtractedFact.company_id == ctx.company.id, m.ExtractedFact.validated.is_(True),
                m.ExtractedFact.key.in_(["contingent_liabilities", "contingent_liability_total"]))
                .order_by(m.ExtractedFact.period_end.desc().nulls_last())).scalars():
            amount = _num_from_value(f.value)
            if amount is not None:
                when, src = f.period_end, _fact_source(f)
                break
    if amount is None:
        return unknown("no contingent-liability amount")
    fd = ctx.fin()
    nw_dates = fd.bs_dates("equity") if fd else []
    nw_date = max((d for d in nw_dates if when is None or d <= when), default=None)
    nw = fd.bs("equity", nw_date) if fd and nw_date else None
    if not nw or nw <= 0:
        return unknown("no positive net worth")
    pct = amount / nw * 100
    lim = float(ctx.params.get("pct_of_net_worth_min", 25))
    vals = {"contingent_liabilities_inr": amount, "net_worth_inr": nw, "pct_of_net_worth": pct, "threshold": lim}
    if pct >= lim:
        return flag(f"Contingent liabilities are {pct:.1f}% of net worth", values=vals, dates=[when, nw_date],
                    sources=[src])
    return clear(**vals)


#: Filings about old issues, bonds, or shares and warrants of another company: not a new share issue.
_NOT_ISSUE_RX = re.compile(r"esop|esos|employee stock|debenture|\bncd|non[- ]?convertible|monitoring agency|"
                           r"statement of (?:nil )?deviation|change in rta|registrar|clarification|"
                           r"(?:^|\b)(?:updates on )?acquisition\b(?!.*preferential issue)", re.I | re.S)
_ISSUE_RX = re.compile(r"preferential|qualified institution|\bqip\b|warrant|rights issue|allot\w*", re.I)


@rule("equity_dilution")
def equity_dilution(ctx: RuleContext) -> RuleResult:
    if not ctx.has_announcements():
        return unknown("no announcements for this company")
    since = ctx.since(3 * 365)
    issues = [a for a in ctx.announcements() if a["date"] >= since and "fund_raising" in a["tags"]
              and _ISSUE_RX.search(a["text"]) and not _NOT_ISSUE_RX.search(a["text"])
              and not (ctx.is_financial and re.search(r"private placement", a["text"], re.I)
                       and not re.search(r"equity|preferential|warrant", a["text"], re.I))]  # lenders place bonds
    months = {}
    for a in issues:  # an issue gives several filings (intimation, outcome, allotment): count months
        months.setdefault(a["date"].strftime("%Y-%m"), a)
    limit = int(ctx.params.get("issues_in_3_years", 2))
    if len(months) >= limit:
        return flag(f"{len(months)} equity issues (preferential / QIP / warrants / rights) in 3 years",
                    values={"issue_months": sorted(months), "threshold": limit},
                    dates=[a["date"] for a in months.values()], sources=[_ann_source(a) for a in months.values()][:10])
    return clear(issue_months=sorted(months))


@rule("other_income_dependence")
def other_income_dependence(ctx: RuleContext) -> RuleResult:
    mv = ctx.metric("other_income_share_pbt")
    if mv is None or mv.value is None:
        return unknown("metric other_income_share_pbt missing")
    lim = float(ctx.params.get("pct_of_pbt_min", 30))
    if mv.value >= lim:
        return flag(f"Other income is {mv.value:.1f}% of profit before tax ({mv.period_type} {mv.period_end})",
                    values={"other_income_share_pbt": mv.value, "threshold": lim}, dates=[mv.period_end],
                    sources=[{"label": "metric other_income_share_pbt (XBRL)"}])
    return clear(other_income_share_pbt=mv.value)


@rule("beneish_manipulator")
def beneish_manipulator(ctx: RuleContext) -> RuleResult:
    mv = ctx.metric("beneish_m")
    if mv is None or mv.value is None:
        return unknown((mv.meta or {}).get("reason", "metric beneish_m missing") if mv else "metric beneish_m missing")
    thr = float(ctx.params.get("threshold", -1.78))
    if mv.value > thr:
        return flag(f"Beneish M-score {mv.value:.2f} is above {thr:g} (FY {mv.period_end})",
                    values={"beneish_m": mv.value, "threshold": thr, "components": (mv.meta or {}).get("components")},
                    dates=[mv.period_end], sources=[{"label": "metric beneish_m (XBRL)"}])
    return clear(beneish_m=mv.value)


@rule("guidance_missed_repeatedly")
def guidance_missed_repeatedly(ctx: RuleContext) -> RuleResult:
    resolved = [g for g in ctx.guidance() if g.status in ("met", "partly_met", "missed")
                and (g.resolved_on is None or g.resolved_on <= ctx.as_of)]
    if not resolved:
        return unknown("no resolved guidance")
    resolved.sort(key=lambda g: (g.resolved_on or g.due_period_end or date.min), reverse=True)
    last = resolved[:6]
    misses = [g for g in last if g.status == "missed"]
    lim = int(ctx.params.get("misses_in_last_6", 3))
    if len(misses) >= lim:
        return flag(f"Management missed {len(misses)} of its last {len(last)} checked targets",
                    values={"missed": [{"metric": g.metric, "target": g.target_text, "due": g.due_period_end}
                                       for g in misses], "checked": len(last), "threshold": lim},
                    dates=[g.due_period_end for g in misses],
                    sources=[{"document_id": g.made_in_document_id, "page": g.page, "quote": g.quote[:300],
                              "label": f"guidance {g.metric}"} for g in misses])
    return clear(missed=len(misses), checked=len(last))


@rule("exchange_penalty")
def exchange_penalty(ctx: RuleContext) -> RuleResult:
    if not (ctx.regulator_has_data("NSE") or ctx.regulator_has_data("BSE")):
        return unknown("no exchange fine lists collected")
    since = ctx.since(WINDOW_EXCHANGE_FINE_DAYS)
    rows = [r for r in ctx.regulatory() if r.regulator in ("NSE", "BSE") and r.action_type in ("fine", "penalty")
            and (r.order_date is None or r.order_date >= since)]
    res = _reg_result(*_reg_split(rows), "exchange fine(s) for listing-rule non-compliance in 2 years")
    return res or clear("no exchange fine in 2 years")


@rule("sebi_order_other")
def sebi_order_other(ctx: RuleContext) -> RuleResult:
    if not ctx.regulator_has_data("SEBI"):
        return unknown("no SEBI orders collected yet")
    since = ctx.since(WINDOW_SEBI_OTHER_DAYS)
    rows = [r for r in ctx.regulatory() if r.regulator == "SEBI" and not SEBI_FRAUD_RX.search(r.title or "")
            and (r.order_date is None or r.order_date >= since)]
    res = _reg_result(*_reg_split(rows), "other SEBI order(s) in 3 years")
    return res or clear("no other SEBI order in 3 years")


# --------------------------------------------------------------------------- engine


def rule_specs() -> dict[str, dict[str, Any]]:
    return dict(load_yaml("redflags").get("rules") or {})


def evaluate_company(session: Session, company: m.Company, as_of: date,
                     global_cache: dict | None = None, only: Iterable[str] | None = None) -> dict[str, RuleResult]:
    """Run every configured rule for one company. A rule that raises gives ``unknown``."""
    ctx = RuleContext(session, company, as_of, global_cache)
    out: dict[str, RuleResult] = {}
    for rule_id, spec in rule_specs().items():
        if only is not None and rule_id not in set(only):
            continue
        fn = RULES.get(rule_id)
        if fn is None:
            out[rule_id] = unknown("rule has no implementation")
            continue
        ctx.params = dict(spec.get("params") or {})
        try:
            res = fn(ctx)
        except Exception as exc:  # one broken rule must not stop the others
            log.exception("rule %s failed for %s", rule_id, company.isin)
            res = unknown(f"error: {type(exc).__name__}: {exc}")
        if res.is_flag:
            res.evidence.setdefault("params", ctx.params)
        out[rule_id] = res
    return out


def apply_results(session: Session, company: m.Company, results: dict[str, RuleResult]) -> dict[str, list[str]]:
    """Open / refresh / close flags of one company. Returns rule ids per action."""
    specs = rule_specs()
    F = m.Flag
    open_flags = {f.rule_id: f for f in session.execute(
        select(F).where(F.company_id == company.id, F.status == "open")).scalars()}
    records, opened, refreshed, closed = [], [], [], []
    for rule_id, res in results.items():
        spec = specs.get(rule_id, {})
        if res.is_flag:
            records.append(FlagRecord(isin=company.isin, rule_id=rule_id,
                                      severity=res.severity or spec.get("severity", Severity.WARNING.value),
                                      title=res.evidence.pop("title", None) or spec.get("title") or rule_id.replace("_", " ").capitalize(),
                                      evidence=res.evidence))
            (refreshed if rule_id in open_flags else opened).append(rule_id)
        elif rule_id in open_flags and (res.status == CLEAR or (
                res.status == UNKNOWN and not res.note.startswith("error:"))):
            f = open_flags[rule_id]
            f.status = "closed"
            reason = res.note or "rule no longer true"
            if res.status == UNKNOWN:
                reason = f"data no longer supports the flag: {reason}"
            f.evidence = {**(f.evidence or {}), "closed_reason": reason}
            closed.append(rule_id)
    session.flush()
    if records:
        repo.save_flags(session, records)
    return {"opened": opened, "refreshed": refreshed, "closed": closed}


def run_flags(session: Session, companies: Iterable[m.Company], as_of: date) -> dict[str, Any]:
    """Evaluate and apply all rules for many companies."""
    g: dict[str, Any] = {}
    summary: dict[str, Any] = {"companies": 0, "opened": 0, "refreshed": 0, "closed": 0,
                               "unknown_by_rule": {}, "flags": {}}
    for c in companies:
        results = evaluate_company(session, c, as_of, g)
        acts = apply_results(session, c, results)
        summary["companies"] += 1
        for k in ("opened", "refreshed", "closed"):
            summary[k] += len(acts[k])
        for rid, r in results.items():
            if r.status == UNKNOWN:
                summary["unknown_by_rule"][rid] = summary["unknown_by_rule"].get(rid, 0) + 1
        flagged = [f"{rid}({r.severity or rule_specs().get(rid, {}).get('severity')})"
                   for rid, r in results.items() if r.is_flag]
        if flagged:
            summary["flags"][c.isin] = flagged
    return summary
