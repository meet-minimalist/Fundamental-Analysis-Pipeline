"""Filing calendar engine: ``expected_event`` rows for deep-tier / pilot / watchlist companies.

Status flow of one row (company, event_type, period_end)::

    expected --(board meeting / call date / AGM date known)--> announced
    expected | announced | overdue --(filing arrives)--> received --(data parsed)--> processed
    expected | announced --(due date passed, filing window fully observed)--> overdue

* ``build``                creates rows for each fiscal quarter from ``history_years`` back to the
                           next quarter (rows are never deleted; the due date follows the rules
                           until an actual date is known).
* ``apply_event_calendar`` uses exchange event-calendar records: board-meeting dates become the
                           ``scheduled_date`` of the results event; AGM dates set the annual-report due date.
* ``apply_announcements``  matches classified announcements (period from the text) to rows:
                           filings mark rows received; board-meeting notices and earnings-call
                           schedules mark rows announced (a call date sets the transcript due date).
* ``apply_documents``      uses stored documents and parsed data (financial facts, shareholding)
                           to mark rows received / processed.
* ``mark_overdue``         past the due date and still not received. A row becomes overdue only when
                           announcements of the company cover the whole filing window (period end ..
                           due date), so missing history is not reported as a late filing.
                           Transcripts become overdue only when a call date is known.

Every function is idempotent and takes a SQLAlchemy session (the caller commits).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from stockintel.calendar_engine.rules import CalendarRules, ExpectedSpec, get_rules
from stockintel.core import models as m
from stockintel.core.config import get_settings
from stockintel.core.contracts import DocType, EventCalendarRecord, EventStatus, EventType, ParseStatus
from stockintel.core.logging import get_logger
from stockintel.core.periods import (
    add_months,
    fiscal_quarter,
    fiscal_year,
    fiscal_year_end,
    previous_quarter_end,
    quarter_end,
    quarter_ends_between,
)
from stockintel.markets.india.exchange_common import period_end_from_text

log = get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")
E, S = EventType, EventStatus
OPEN_STATUSES = (S.EXPECTED.value, S.ANNOUNCED.value, S.OVERDUE.value)
DONE_STATUSES = (S.RECEIVED.value, S.PROCESSED.value)

# announcement / document type -> event type it fulfils
DOC_TO_EVENT: dict[str, str] = {
    DocType.RESULTS.value: E.RESULTS.value,
    DocType.RESULTS_XBRL.value: E.RESULTS.value,
    DocType.SHAREHOLDING_XBRL.value: E.SHAREHOLDING.value,
    DocType.GOVERNANCE_XBRL.value: E.GOVERNANCE.value,
    DocType.TRANSCRIPT.value: E.TRANSCRIPT.value,
    DocType.ANNUAL_REPORT.value: E.ANNUAL_REPORT.value,
}
CALL_TAGS = {"analyst_meet", "earnings_call"}
# an earnings call (not a one-to-one analyst / investor meeting)
_CALL_WORDS = re.compile(r"(earnings|conference|con\.?|results?|investors?)\s*(conference\s*)?call|concall", re.I)
_RESULT_WORDS = re.compile(r"financial results?|results? for the|audited|un-?audited", re.I)


# --------------------------------------------------------------------------- helpers


def ist_date(dt: datetime | date | None) -> date | None:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(IST).date()
    return dt


def today_ist() -> date:
    return datetime.now(IST).date()


def normalize_quarter_end(d: date | None, fy_end_month: int = 3) -> date | None:
    """Return ``d`` when it is a fiscal quarter end of the company, else None."""
    if d is None:
        return None
    qe = quarter_end(fiscal_year(d, fy_end_month), fiscal_quarter(d, fy_end_month), fy_end_month)
    return qe if qe == d else None


def periods_for(today: date, fy_end_month: int = 3, history_years: int = 5) -> list[date]:
    """Quarter ends from ``history_years`` back up to the quarter after the current one."""
    current = quarter_end(fiscal_year(today, fy_end_month), fiscal_quarter(today, fy_end_month), fy_end_month)
    nxt = quarter_ends_between(current + timedelta(days=1), current + timedelta(days=100), fy_end_month)[0]
    return quarter_ends_between(add_months(today, -12 * history_years), nxt, fy_end_month)


_MONTHS = {name: i for i, name in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATE_PATTERNS = (
    re.compile(_MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.I),  # November 10, 2026
    re.compile(r"(\d{1,2})(?:st|nd|rd|th)?(?:\s+day\s+of)?[\s-]+" + _MON + r",?[\s-]+(\d{4})", re.I),  # 10th November 2026
    re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b"),  # 10-11-2026 (day first, Indian style)
)


def dates_in_text(text: str | None) -> list[date]:
    """All calendar dates written in ``text`` (English month names or dd-mm-yyyy)."""
    if not text:
        return []
    out: list[date] = []
    for i, pat in enumerate(_DATE_PATTERNS):
        for mt in pat.finditer(text):
            try:
                if i == 0:
                    mon, day, year = _MONTHS[mt.group(1)[:3].lower()], int(mt.group(2)), int(mt.group(3))
                elif i == 1:
                    day, mon, year = int(mt.group(1)), _MONTHS[mt.group(2)[:3].lower()], int(mt.group(3))
                else:
                    day, mon, year = int(mt.group(1)), int(mt.group(2)), int(mt.group(3))
                out.append(date(year, mon, day))
            except (KeyError, ValueError):
                continue
    return out


def event_date_from_text(text: str | None, announced: date, max_days: int = 90) -> date | None:
    """The earliest date in ``text`` on or after the announcement date (a meeting / call date)."""
    cands = [d for d in dates_in_text(text) if announced <= d <= announced + timedelta(days=max_days)]
    return min(cands) if cands else None


def previous_fy_end(d: date, fy_end_month: int = 3) -> date:
    """The last fiscal-year end strictly before ``d``."""
    fy_end = fiscal_year_end(fiscal_year(d, fy_end_month), fy_end_month)
    return fy_end if fy_end < d else fiscal_year_end(fiscal_year(d, fy_end_month) - 1, fy_end_month)


def _append_note(old: str | None, new: str) -> str:
    if not old:
        return new
    return old if new in old else f"{old}; {new}"[:2000]


@dataclass
class Target:
    id: int
    isin: str
    fy_end_month: int
    symbols: dict[str, str]


def target_companies(session: Session, isins: Iterable[str] | None = None) -> list[Target]:
    """Deep tier (C), pilot and watchlist companies (or exactly ``isins``)."""
    stmt = select(m.Company.id, m.Company.isin, m.Company.fy_end_month)
    if isins is not None:
        stmt = stmt.where(m.Company.isin.in_(list(isins)))
    else:
        stmt = stmt.where(or_(m.Company.tier == "C", m.Company.in_pilot.is_(True), m.Company.is_watchlist.is_(True)),
                          m.Company.status == "active")
    rows = session.execute(stmt.order_by(m.Company.isin)).all()
    ids = [r[0] for r in rows]
    syms: dict[int, dict[str, str]] = {}
    if ids:
        for cid, exch, sym in session.execute(
            select(m.Listing.company_id, m.Listing.exchange, m.Listing.symbol).where(m.Listing.company_id.in_(ids))
        ):
            syms.setdefault(cid, {})[exch] = sym
    return [Target(r[0], r[1], r[2] or 3, syms.get(r[0], {})) for r in rows]


# --------------------------------------------------------------------------- build


def build(session: Session, *, today: date | None = None, isins: Iterable[str] | None = None,
          history_years: int | None = None, rules: CalendarRules | None = None) -> dict[str, int]:
    """Create expected events (idempotent). Existing rows keep their status; their due date
    follows the rules while no actual date (``scheduled_date``) is known."""
    today = today or today_ist()
    rules = rules or get_rules()
    years = get_settings().universe.history_years if history_years is None else history_years
    targets = target_companies(session, isins)
    rows: list[dict[str, Any]] = []
    for t in targets:
        for pe in periods_for(today, t.fy_end_month, years):
            for spec in rules.expected_for_quarter(pe, t.fy_end_month):
                rows.append({"company_id": t.id, "event_type": spec.event_type, "period_end": spec.period_end,
                             "due_date": spec.due_date, "status": S.EXPECTED.value, "notes": spec.notes})
    for start in range(0, len(rows), 1000):
        stmt = pg_insert(m.ExpectedEvent).values(rows[start:start + 1000])
        stmt = stmt.on_conflict_do_update(
            index_elements=["company_id", "event_type", "period_end"],
            set_={"due_date": stmt.excluded.due_date, "updated_at": func.now()},
            where=and_(m.ExpectedEvent.scheduled_date.is_(None), m.ExpectedEvent.due_date != stmt.excluded.due_date),
        )
        session.execute(stmt)
    session.flush()
    log.info("calendar build: %d companies, %d expected events (upserted)", len(targets), len(rows))
    return {"companies": len(targets), "events": len(rows)}


# --------------------------------------------------------------------------- row updates


def _row(session: Session, company_id: int, event_type: str, period_end: date) -> m.ExpectedEvent | None:
    return session.execute(
        select(m.ExpectedEvent).where(m.ExpectedEvent.company_id == company_id, m.ExpectedEvent.event_type == event_type,
                                      m.ExpectedEvent.period_end == period_end)
    ).scalar_one_or_none()


def mark_announced(ev: m.ExpectedEvent, when: date, *, due: date | None = None, note: str | None = None) -> bool:
    """Set the actual date; expected/overdue -> announced. Returns True when something changed."""
    changed = ev.scheduled_date != when or (due is not None and ev.due_date != due)
    ev.scheduled_date = when
    if due is not None:
        ev.due_date = due
    if ev.status == S.EXPECTED.value or (ev.status == S.OVERDUE.value and due is not None):
        changed = True
        ev.status = S.ANNOUNCED.value  # mark_overdue sets it back when the new due date has passed too
    if note:
        ev.notes = _append_note(ev.notes, note)
    return changed


def mark_received(ev: m.ExpectedEvent, when: datetime | None, document_id: int | None = None) -> bool:
    """expected | announced | overdue -> received. Late filings keep a note (for the transparency score)."""
    if ev.status in DONE_STATUSES:
        if document_id and ev.document_id is None:
            ev.document_id = document_id
            return True
        return False
    ev.status = S.RECEIVED.value
    ev.received_at = when or datetime.now(UTC)
    if document_id:
        ev.document_id = document_id
    got = ist_date(ev.received_at)
    if ev.due_date and got and got > ev.due_date:
        ev.notes = _append_note(ev.notes, f"filed late by {(got - ev.due_date).days} days")
    return True


def mark_processed(ev: m.ExpectedEvent, when: datetime | None = None, document_id: int | None = None) -> bool:
    if ev.status == S.PROCESSED.value:
        return False
    if ev.status != S.RECEIVED.value:
        mark_received(ev, when, document_id)
    ev.status = S.PROCESSED.value
    return True


# --------------------------------------------------------------------------- exchange event calendar


def _company_lookup(session: Session, targets: Sequence[Target]) -> tuple[dict[str, Target], dict[tuple[str, str], Target]]:
    by_isin = {t.isin: t for t in targets}
    by_symbol = {(exch, sym): t for t in targets for exch, sym in t.symbols.items()}
    return by_isin, by_symbol


def apply_event_calendar(session: Session, records: Sequence[EventCalendarRecord],
                         rules: CalendarRules | None = None, isins: Iterable[str] | None = None) -> dict[str, int]:
    """Board meetings for results -> results ``scheduled_date``; AGM -> annual-report due date."""
    rules = rules or get_rules()
    by_isin, by_symbol = _company_lookup(session, target_companies(session, isins))
    out = {"records": len(records), "matched": 0, "updated": 0}
    for rec in records:
        t = by_isin.get(rec.isin or "") or by_symbol.get((rec.exchange, rec.symbol or ""))
        if t is None:
            continue
        out["matched"] += 1
        purpose = f"{rec.purpose or ''} {(rec.raw or {}).get('bm_desc') or ''}"
        if rec.event_type == E.RESULTS.value or (rec.event_type == E.BOARD_MEETING.value
                                                  and _RESULT_WORDS.search(purpose)):
            pe = normalize_quarter_end(rec.period_end, t.fy_end_month) or previous_quarter_end(rec.event_date,
                                                                                                t.fy_end_month)
            ev = _row(session, t.id, E.RESULTS.value, pe)
            if ev is not None and ev.status not in DONE_STATUSES:
                note = f"board meeting {rec.event_date.isoformat()} ({rec.exchange} calendar)"
                if mark_announced(ev, rec.event_date, note=note):
                    out["updated"] += 1
                if ev.due_date and rec.event_date > ev.due_date:
                    ev.notes = _append_note(ev.notes, "board meeting after the statutory deadline")
        elif rec.event_type == E.AGM.value:
            fy_end = previous_fy_end(rec.event_date, t.fy_end_month)
            ev = _row(session, t.id, E.ANNUAL_REPORT.value, fy_end)
            if ev is not None and ev.status not in DONE_STATUSES:
                if mark_announced(ev, rec.event_date, due=rules.annual_report_due(fy_end, rec.event_date),
                                  note=f"AGM {rec.event_date.isoformat()}"):
                    out["updated"] += 1
    session.flush()
    return out


# --------------------------------------------------------------------------- announcements


def announcement_period(event_type: str, text: str | None, announced: date, fy_end_month: int = 3) -> date | None:
    """Period end that an announcement refers to: from the text, else the usual period for its type."""
    found = period_end_from_text(text)
    if event_type == E.ANNUAL_REPORT.value:
        if found is not None and found.month == (fy_end_month or 3) and found < announced:
            return found
        return previous_fy_end(announced, fy_end_month)
    pe = normalize_quarter_end(found, fy_end_month) if found is not None and found <= announced else None
    return pe or previous_quarter_end(announced, fy_end_month)


def apply_announcements(session: Session, *, since: datetime | None = None, isins: Iterable[str] | None = None,
                        rules: CalendarRules | None = None) -> dict[str, int]:
    """Match classified announcements of target companies to expected events."""
    rules = rules or get_rules()
    targets = {t.id: t for t in target_companies(session, isins)}
    out = {"announcements": 0, "received": 0, "announced": 0}
    if not targets:
        return out
    A = m.Announcement
    stmt = select(A).where(A.company_id.in_(list(targets))).order_by(A.announced_at)
    if since is not None:
        stmt = stmt.where(A.announced_at >= since)
    for ann in session.execute(stmt).scalars():
        t = targets[ann.company_id]
        text = f"{ann.subject or ''} {ann.body or ''}"
        ann_day = ist_date(ann.announced_at)
        tags = set(ann.classified_tags or [])
        ctype = ann.classified_type or ""
        out["announcements"] += 1
        if ctype in DOC_TO_EVENT:
            et = DOC_TO_EVENT[ctype]
            pe = announcement_period(et, text, ann_day, t.fy_end_month)
            ev = _row(session, t.id, et, pe) if pe else None
            if ev is not None and mark_received(ev, ann.announced_at, ann.document_id):
                out["received"] += 1
            continue
        if ctype == DocType.BOARD_MEETING.value and _RESULT_WORDS.search(text):
            when = event_date_from_text(text, ann_day)
            pe = announcement_period(E.RESULTS.value, text, when or ann_day, t.fy_end_month)
            ev = _row(session, t.id, E.RESULTS.value, pe)
            if ev is not None and ev.status not in DONE_STATUSES and when is not None:
                if mark_announced(ev, when, note=f"board meeting {when.isoformat()} (intimation {ann_day.isoformat()})"):
                    out["announced"] += 1
                notice_due = rules.board_notice_due(when)
                if ann_day > notice_due:
                    ev.notes = _append_note(ev.notes, "board-meeting notice later than 2 working days before")
            continue
        if tags & CALL_TAGS and ctype not in (DocType.CONCALL_AUDIO.value,) and _CALL_WORDS.search(text):
            when = event_date_from_text(text, ann_day)
            if when is None:
                continue
            pe = announcement_period(E.TRANSCRIPT.value, text, when, t.fy_end_month)
            ev = _row(session, t.id, E.TRANSCRIPT.value, pe)
            if ev is not None and ev.status not in DONE_STATUSES:
                if mark_announced(ev, when, due=rules.transcript_due(when), note=f"earnings call {when.isoformat()}"):
                    out["announced"] += 1
    session.flush()
    return out


# --------------------------------------------------------------------------- documents and parsed data


def apply_documents(session: Session, isins: Iterable[str] | None = None) -> dict[str, int]:
    """Stored documents -> received (parsed -> processed); financial facts / shareholding rows -> processed."""
    targets = {t.id: t for t in target_companies(session, isins)}
    out = {"received": 0, "processed": 0}
    if not targets:
        return out
    ids = list(targets)
    D = m.Document
    docs = session.execute(
        select(D.id, D.company_id, D.doc_type, D.period_end, D.published_at, D.created_at, D.parse_status).where(
            D.company_id.in_(ids), D.doc_type.in_(list(DOC_TO_EVENT)), D.period_end.is_not(None))
    ).all()
    for doc_id, cid, dtype, pe, published, created, status in docs:
        et = DOC_TO_EVENT[dtype]
        fy = targets[cid].fy_end_month
        period = pe if et == E.ANNUAL_REPORT.value else normalize_quarter_end(pe, fy)
        ev = _row(session, cid, et, period) if period else None
        if ev is None:
            continue
        if status == ParseStatus.PARSED.value and et != E.RESULTS.value:
            if mark_processed(ev, published or created, doc_id):
                out["processed"] += 1
        elif mark_received(ev, published or created, doc_id):
            out["received"] += 1

    # results: parsed XBRL numbers for the quarter (or the full year for Q4)
    ff = session.execute(
        select(m.FinancialFact.company_id, m.FinancialFact.period_end, func.min(m.FinancialFact.created_at))
        .where(m.FinancialFact.company_id.in_(ids), m.FinancialFact.period_type.in_(["Q", "FY", "H"]))
        .group_by(m.FinancialFact.company_id, m.FinancialFact.period_end)
    ).all()
    for cid, pe, first in ff:
        ev = _row(session, cid, E.RESULTS.value, pe)
        if ev is not None and mark_processed(ev, first):
            out["processed"] += 1
    sh = session.execute(
        select(m.Shareholding.company_id, m.Shareholding.period_end, func.min(m.Shareholding.created_at))
        .where(m.Shareholding.company_id.in_(ids)).group_by(m.Shareholding.company_id, m.Shareholding.period_end)
    ).all()
    for cid, pe, first in sh:
        ev = _row(session, cid, E.SHAREHOLDING.value, pe)
        if ev is not None and mark_processed(ev, first):
            out["processed"] += 1
    session.flush()
    return out


# --------------------------------------------------------------------------- overdue


def coverage_start(session: Session, company_ids: Sequence[int]) -> dict[tuple[int, str], date]:
    """Per (company, event type): the first period / date from which a missing filing is visible.

    * results, transcript: the first announcement of the company (filings arrive as announcements)
    * shareholding: the first stored shareholding period (the collector covers this company)
    * governance, annual_report: the first stored document of that type
    No entry = we do not collect this filing for the company yet, so nothing can be overdue."""
    out: dict[tuple[int, str], date] = {}
    if not company_ids:
        return out
    ids = list(company_ids)
    for cid, first in session.execute(
        select(m.Announcement.company_id, func.min(m.Announcement.announced_at))
        .where(m.Announcement.company_id.in_(ids)).group_by(m.Announcement.company_id)
    ):
        if first is not None:
            out[(cid, E.RESULTS.value)] = out[(cid, E.TRANSCRIPT.value)] = ist_date(first)
    for cid, first in session.execute(
        select(m.Shareholding.company_id, func.min(m.Shareholding.period_end))
        .where(m.Shareholding.company_id.in_(ids)).group_by(m.Shareholding.company_id)
    ):
        out[(cid, E.SHAREHOLDING.value)] = first + timedelta(days=1)
    for cid, dtype, first in session.execute(
        select(m.Document.company_id, m.Document.doc_type, func.min(m.Document.period_end))
        .where(m.Document.company_id.in_(ids), m.Document.period_end.is_not(None),
               m.Document.doc_type.in_([DocType.GOVERNANCE_XBRL.value, DocType.ANNUAL_REPORT.value]))
        .group_by(m.Document.company_id, m.Document.doc_type)
    ):
        out[(cid, DOC_TO_EVENT[dtype])] = first + timedelta(days=1)
    return out


def mark_overdue(session: Session, *, today: date | None = None, isins: Iterable[str] | None = None) -> dict[str, int]:
    """Open rows past their due date whose filing we can observe -> overdue (and back, when that no
    longer holds, for example after a rules or coverage change)."""
    today = today or today_ist()
    ids = [t.id for t in target_companies(session, isins)]
    cover = coverage_start(session, ids)
    out = {"overdue": 0, "unknown_history": 0, "reopened": 0}
    if not ids:
        return out
    X = m.ExpectedEvent
    rows = session.execute(
        select(X).where(X.company_id.in_(ids), X.status.in_(list(OPEN_STATUSES)))
    ).scalars().all()
    for ev in rows:
        start = cover.get((ev.company_id, ev.event_type))
        visible = start is not None and ev.period_end >= start
        late = ev.due_date is not None and ev.due_date < today
        if ev.event_type == E.TRANSCRIPT.value and ev.scheduled_date is None:
            visible = False  # no call announced: not a late filing (the transparency module judges this)
        if late and visible:
            if ev.status != S.OVERDUE.value:
                ev.status = S.OVERDUE.value
                ev.notes = _append_note(ev.notes, f"overdue since {ev.due_date.isoformat()}")
                out["overdue"] += 1
        else:
            if late:
                out["unknown_history"] += 1
            if ev.status == S.OVERDUE.value:
                ev.status = S.ANNOUNCED.value if ev.scheduled_date else S.EXPECTED.value
                out["reopened"] += 1
    session.flush()
    return out


# --------------------------------------------------------------------------- one call


def refresh(session: Session, *, today: date | None = None, isins: Iterable[str] | None = None,
            calendar_records: Sequence[EventCalendarRecord] | None = None, since: datetime | None = None,
            history_years: int | None = None) -> dict[str, Any]:
    """build -> event calendar -> announcements -> documents -> overdue."""
    rules = get_rules()
    isins = list(isins) if isins is not None else None
    out: dict[str, Any] = {"build": build(session, today=today, isins=isins, history_years=history_years, rules=rules)}
    if calendar_records:
        out["event_calendar"] = apply_event_calendar(session, calendar_records, rules, isins)
    out["announcements"] = apply_announcements(session, since=since, isins=isins, rules=rules)
    out["documents"] = apply_documents(session, isins)
    out["overdue"] = mark_overdue(session, today=today, isins=isins)
    return out


def upcoming(session: Session, *, days: int = 14, today: date | None = None, statuses: Sequence[str] | None = None,
             include_overdue: bool = True) -> list[tuple[m.ExpectedEvent, m.Company]]:
    """Events due (or scheduled) in the next ``days`` days, plus overdue ones."""
    today = today or today_ist()
    X = m.ExpectedEvent
    when = func.coalesce(X.scheduled_date, X.due_date)
    cond = and_(when >= today, when <= today + timedelta(days=days))
    if include_overdue:
        cond = or_(cond, X.status == S.OVERDUE.value)
    stmt = select(X, m.Company).join(m.Company, m.Company.id == X.company_id).where(cond)
    if statuses:
        stmt = stmt.where(X.status.in_(list(statuses)))
    return list(session.execute(stmt.order_by(when, m.Company.name)).tuples())


def status_counts(session: Session) -> dict[str, int]:
    X = m.ExpectedEvent
    return {s: n for s, n in session.execute(select(X.status, func.count()).group_by(X.status))}


def reset_open_rows(session: Session, company_ids: Sequence[int]) -> None:  # pragma: no cover - maintenance
    """Maintenance: set open rows back to expected (after a rules change)."""
    session.execute(update(m.ExpectedEvent).where(m.ExpectedEvent.company_id.in_(list(company_ids)),
                                                  m.ExpectedEvent.status.in_(OPEN_STATUSES))
                    .values(status=S.EXPECTED.value))


__all__ = [
    "ExpectedSpec", "Target", "apply_announcements", "apply_documents", "apply_event_calendar", "build",
    "dates_in_text", "event_date_from_text", "mark_overdue", "periods_for", "refresh", "target_companies",
    "upcoming",
]
