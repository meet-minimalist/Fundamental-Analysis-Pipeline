"""Plain functions behind the Procrastinate tasks (testable without the queue).

Every flow is idempotent: it can run again after a crash or a restart. Each returns a small
JSON-able dict (counts, statuses). The task wrappers in ``stockintel.jobs.tasks`` only add the
queue, retries, locks and the fan-out of follow-up jobs.

Modules of other work packages (management, business, scoring, reports, third party) are imported
at call time; when one is missing the flow logs it and returns ``{"skipped": ...}``.
"""

from __future__ import annotations

import dataclasses
import importlib
import json
import pkgutil
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select, text

from stockintel.core import models as m
from stockintel.core.config import get_settings
from stockintel.core.contracts import DocType, FilingRef, ParseStatus
from stockintel.core.db import session_scope
from stockintel.core.logging import get_logger
from stockintel.core.storage import Storage

log = get_logger(__name__)

KEEP_BACKUPS = 14
LLM_DOC_TYPES = (DocType.ANNUAL_REPORT.value, DocType.TRANSCRIPT.value, DocType.PRESENTATION.value,
                 DocType.RATING_RATIONALE.value)
DEFAULT_DOC_TYPES = LLM_DOC_TYPES
# Facts made without an LLM (text scans, FinBERT). They do not mean "LLM extraction done" (SQL LIKE patterns).
NON_LLM_MODELS = ("din-scan%", "finbert:%")
# announcement types that start work for a deep-tier company
ANNOUNCEMENT_ACTIONS: dict[str, str] = {
    DocType.RESULTS.value: "results",
    DocType.RESULTS_XBRL.value: "results",
    DocType.SHAREHOLDING_XBRL.value: "shareholding",
    DocType.TRANSCRIPT.value: "documents",
    DocType.PRESENTATION.value: "documents",
    DocType.ANNUAL_REPORT.value: "documents",
    DocType.RATING_RATIONALE.value: "documents",
}
CRA_SOURCES = {"crisil": "cra_crisil", "icra": "cra_icra", "care": "cra_care", "indiaratings": "cra_indiaratings",
               "india ratings": "cra_indiaratings", "acuite": "cra_acuite", "infomerics": "cra_infomerics",
               "brickwork": "cra_brickwork"}


class LLMNotReady(RuntimeError):
    """The local LLM server does not answer. The job is retried later."""


# --------------------------------------------------------------------------- small helpers


def now_utc() -> datetime:
    return datetime.now(UTC)


def today_ist() -> date:
    from stockintel.calendar_engine.engine import today_ist as _t

    return _t()


def as_date(v: date | str | None) -> date | None:
    if v is None or isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def as_datetime(v: datetime | str | None) -> datetime | None:
    if v is None or isinstance(v, datetime):
        return v
    dt = datetime.fromisoformat(str(v))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def jsonable(obj: Any) -> Any:
    """Make results safe for logs / JSON (dataclasses, dates, records)."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        obj = {k: v for k, v in dataclasses.asdict(obj).items() if k != "rows"}
    if hasattr(obj, "model_dump"):
        obj = obj.model_dump()
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items() if k != "records"}
    if isinstance(obj, list | tuple | set):
        return [jsonable(v) for v in obj]
    if isinstance(obj, date | datetime):
        return obj.isoformat()
    if isinstance(obj, int | float | str | bool) or obj is None:
        return obj
    return str(obj)


def call_optional(module: str, func_name: str, *args: Any, **kwargs: Any) -> Any:
    """Call ``module.func_name`` if it exists (modules of parallel work packages)."""
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name and module.startswith(exc.name):
            log.warning("%s is not available yet; skipped %s", module, func_name)
            return {"skipped": f"module {module} not found"}
        raise
    fn = getattr(mod, func_name, None)
    if fn is None:
        log.warning("%s.%s is not available yet; skipped", module, func_name)
        return {"skipped": f"{module}.{func_name} not found"}
    return fn(*args, **kwargs)


def priority_key(tier: str | None, is_watchlist: bool | None, backfill: bool = False) -> str:
    if backfill:
        return "backfill"
    if is_watchlist:
        return "watchlist"
    if tier == "C":
        return "deep_tier"
    if tier == "B":
        return "tier_b"
    return "normal"


def priority_for_isin(isin: str, backfill: bool = False) -> int:
    from stockintel.jobs.app import PRIORITY

    with session_scope() as s:
        row = s.execute(select(m.Company.tier, m.Company.is_watchlist).where(m.Company.isin == isin)).first()
    return PRIORITY[priority_key(row[0] if row else None, row[1] if row else None, backfill)]


def deep_tier_companies(limit: int | None = None, isins: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Tier C, pilot and watchlist companies: [{isin, symbol, tier, watchlist, priority_key}], watchlist first."""
    with session_scope() as s:
        stmt = select(m.Company.isin, m.Company.primary_symbol, m.Company.tier, m.Company.is_watchlist,
                      m.Company.name)
        if isins is not None:
            stmt = stmt.where(m.Company.isin.in_(list(isins)))
        else:
            stmt = stmt.where(or_(m.Company.tier == "C", m.Company.in_pilot.is_(True),
                                  m.Company.is_watchlist.is_(True)), m.Company.status == "active")
        rows = s.execute(stmt.order_by(m.Company.is_watchlist.desc(), m.Company.isin)).all()
    out = [{"isin": r[0], "symbol": r[1], "tier": r[2], "watchlist": bool(r[3]), "name": r[4],
            "priority_key": priority_key(r[2], r[3])} for r in rows]
    return out[:limit] if limit else out


def nse_symbols(isins: Sequence[str]) -> list[str]:
    with session_scope() as s:
        rows = s.execute(select(m.Listing.symbol).join(m.Company, m.Company.id == m.Listing.company_id)
                         .where(m.Company.isin.in_(list(isins)), m.Listing.exchange == "NSE")).scalars().all()
    return sorted(set(rows))


# --------------------------------------------------------------------------- exchange data


def sync_companies() -> dict[str, Any]:
    from stockintel.markets.india import exchange_service as ex

    return ex.sync_companies()


def sync_industries(symbols: Sequence[str] | None = None) -> dict[str, Any]:
    from stockintel.markets.india import exchange_service as ex

    return jsonable(ex.sync_industries(symbols))


def sync_prices(trade_date: date | str | None = None) -> dict[str, Any]:
    from stockintel.markets.india import exchange_service as ex

    d = as_date(trade_date) or ex.last_trading_day(today_ist())
    return {"trade_date": d.isoformat(), **ex.sync_prices(d)}


def sync_prices_range(days: int, end: date | None = None) -> dict[str, Any]:
    """Prices for the last ``days`` weekdays (holidays give empty files and are skipped)."""
    from stockintel.markets.india import exchange_service as ex

    d = ex.last_trading_day(end or today_ist())
    out: dict[str, Any] = {}
    done = 0
    while done < days:
        if d.weekday() < 5:
            out[d.isoformat()] = ex.sync_prices(d)
            done += 1
        d -= timedelta(days=1)
    return out


def sync_announcements(since: datetime | str | None = None, *, hours: float = 2.0,
                       symbols: Sequence[str] | None = None, until: datetime | str | None = None) -> dict[str, Any]:
    from stockintel.markets.india import exchange_service as ex

    since_dt = as_datetime(since) or now_utc() - timedelta(hours=hours)
    out = ex.sync_announcements(since_dt, as_datetime(until), symbols=symbols)
    return {"since": since_dt.isoformat(), **out}


def new_announcement_work(since: datetime | str, *, isins: Iterable[str] | None = None) -> dict[str, list[str]]:
    """Deep-tier companies with new filings since ``since``: {isin: ["results" | "shareholding" | "documents:<type>"]}."""
    since_dt = as_datetime(since)
    targets = {c["isin"] for c in deep_tier_companies(isins=isins)}
    out: dict[str, set[str]] = {}
    with session_scope() as s:
        rows = s.execute(
            select(m.Company.isin, m.Announcement.classified_type)
            .join(m.Company, m.Company.id == m.Announcement.company_id)
            .where(m.Announcement.created_at >= since_dt, m.Announcement.classified_type.in_(list(ANNOUNCEMENT_ACTIONS)))
        ).all()
    for isin, ctype in rows:
        if isin not in targets:
            continue
        action = ANNOUNCEMENT_ACTIONS[ctype]
        out.setdefault(isin, set()).add(f"documents:{ctype}" if action == "documents" else action)
    return {k: sorted(v) for k, v in out.items()}


def changed_companies(since: datetime | str) -> list[str]:
    """Companies with new announcements, financial facts, ratings or surveillance rows since ``since``."""
    since_dt = as_datetime(since)
    q = text("""
        SELECT DISTINCT c.isin FROM company c WHERE c.id IN (
            SELECT company_id FROM announcement WHERE created_at >= :t AND company_id IS NOT NULL
            UNION SELECT company_id FROM financial_fact WHERE updated_at >= :t
            UNION SELECT company_id FROM rating_action WHERE updated_at >= :t
            UNION SELECT company_id FROM surveillance_status WHERE updated_at >= :t
            UNION SELECT company_id FROM shareholding WHERE updated_at >= :t)
        ORDER BY 1""")
    with session_scope() as s:
        return list(s.execute(q, {"t": since_dt}).scalars())


# --------------------------------------------------------------------------- calendar


def sync_event_calendar(days_back: int = 7, days_ahead: int = 45, *, apply: bool = True,
                        isins: Iterable[str] | None = None) -> dict[str, Any]:
    """NSE/BSE event calendars -> expected events (board-meeting and AGM dates)."""
    from stockintel.calendar_engine import engine
    from stockintel.markets.india import exchange_service as ex

    today = today_ist()
    res = ex.sync_event_calendar(today - timedelta(days=days_back), today + timedelta(days=days_ahead))
    out = {k: v for k, v in res.items() if k != "records"}
    if apply:
        with session_scope() as s:
            out["applied"] = engine.apply_event_calendar(s, res.get("records") or [], isins=isins)
    return out


def refresh_calendar(*, isins: Iterable[str] | None = None, fetch: bool = False, days_back: int = 7,
                     days_ahead: int = 45, history_years: int | None = None) -> dict[str, Any]:
    """Build / update expected events; optionally read the exchange event calendars first."""
    from stockintel.calendar_engine import engine
    from stockintel.markets.india import exchange_service as ex

    records = []
    if fetch:
        today = today_ist()
        res = ex.sync_event_calendar(today - timedelta(days=days_back), today + timedelta(days=days_ahead))
        records = res.get("records") or []
    with session_scope() as s:
        out = engine.refresh(s, isins=list(isins) if isins is not None else None, calendar_records=records,
                             history_years=history_years)
        out["status_counts"] = engine.status_counts(s)
    return jsonable(out)


# --------------------------------------------------------------------------- XBRL


def _ledger_path(kind: str, isin: str) -> Path:
    return get_settings().data_root / "jobs" / kind / f"{isin}.json"


def _ledger(kind: str, isin: str) -> dict[str, Any]:
    p = _ledger_path(kind, isin)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            return {}
    return {}


def _save_ledger(kind: str, isin: str, data: dict[str, Any]) -> None:
    p = _ledger_path(kind, isin)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


def saved_fact_urls(isin: str) -> set[str]:
    with session_scope() as s:
        rows = s.execute(
            select(m.FinancialFact.meta["source_url"].astext).distinct()
            .join(m.Company, m.Company.id == m.FinancialFact.company_id)
            .where(m.Company.isin == isin, m.FinancialFact.meta["source_url"].astext.is_not(None))
        ).scalars().all()
    return set(rows)


def latest_revisions(refs: Sequence[FilingRef]) -> list[FilingRef]:
    """One XBRL per (period end, period type, basis): the latest published. Oldest period first."""
    best: dict[tuple, FilingRef] = {}
    epoch = datetime.min.replace(tzinfo=UTC)
    for r in refs:
        key = (r.period_end, r.period_type, r.basis)
        cur = best.get(key)
        if cur is None or (as_datetime(r.published_at) or epoch) > (as_datetime(cur.published_at) or epoch):
            best[key] = r
    return sorted(best.values(), key=lambda r: (r.period_end or date.min, as_datetime(r.published_at) or epoch))


def one_basis_per_period(refs: Sequence[FilingRef]) -> list[FilingRef]:
    """Consolidated file of each period; the standalone file only when there is no consolidated one."""
    has_consolidated = {(r.period_end, r.period_type) for r in refs if r.basis == "consolidated"}
    return [r for r in refs if r.basis == "consolidated" or (r.period_end, r.period_type) not in has_consolidated]


def _download(ref: FilingRef) -> bytes:
    from stockintel.markets.india import exchange_service as ex

    with ex.http_client(ref.source) as client:
        return client.get_bytes(ref.url)


def ingest_results_xbrl(isin: str, *, from_date: date | str | None = None, years: int | None = None,
                        max_files: int | None = None, one_basis: bool = False,
                        download: Callable[[FilingRef], bytes] | None = None) -> dict[str, Any]:
    """Result XBRL filings of one company -> financial facts. Latest revision per period and basis;
    URLs already saved (or already tried) are skipped. ``one_basis``: see ``one_basis_per_period``."""
    from stockintel.markets.india import exchange_service as ex
    from stockintel.xbrl import service as xs

    today = today_ist()
    years = get_settings().universe.history_years if years is None else years
    start = as_date(from_date) or today.replace(year=today.year - years)
    refs = [r for r in ex.list_result_filings(isin, start, today) if r.doc_type == DocType.RESULTS_XBRL.value]
    chosen = latest_revisions(refs)
    if one_basis:
        chosen = one_basis_per_period(chosen)
    done = saved_fact_urls(isin)
    ledger = _ledger("xbrl", isin)
    out: dict[str, Any] = {"isin": isin, "filings": len(refs), "latest": len(chosen), "skipped": 0, "parsed": 0,
                           "facts_saved": 0, "errors": []}
    storage = Storage()
    download = download or _download
    for ref in chosen:
        if ref.url in done or ref.url in ledger:
            out["skipped"] += 1
            continue
        if max_files is not None and out["parsed"] >= max_files:
            break
        try:
            data = download(ref)
            period = ref.period_end.isoformat() if ref.period_end else None
            storage.save_raw(data, company_key=isin, doc_type=DocType.RESULTS_XBRL.value, period=period, ext="xml")
            summary = xs.parse_and_save(data, isin, ref.url)
            out["parsed"] += 1
            out["facts_saved"] += summary.saved
            ledger[ref.url] = {"at": now_utc().isoformat(), "saved": summary.saved, "kind": summary.kind}
        except Exception as exc:  # one bad file must not stop the company
            log.warning("XBRL %s of %s failed: %s", ref.url, isin, exc)
            out["errors"].append(f"{ref.url}: {type(exc).__name__}: {exc}"[:300])
    _save_ledger("xbrl", isin, ledger)
    return out


def ingest_shareholding(isin: str, *, years: int | None = None,
                        download: Callable[[FilingRef], bytes] | None = None) -> dict[str, Any]:
    """Shareholding-pattern XBRL of one company -> shareholding + pledge rows (periods not yet stored)."""
    from stockintel.markets.india import exchange_service as ex
    from stockintel.xbrl import service as xs

    today = today_ist()
    years = get_settings().universe.history_years if years is None else years
    start = today.replace(year=today.year - years)
    with session_scope() as s:
        have = set(s.execute(select(m.Shareholding.period_end).distinct()
                             .join(m.Company, m.Company.id == m.Shareholding.company_id)
                             .where(m.Company.isin == isin)).scalars())
    refs = [r for r in ex.list_shareholding_filings(isin) if r.period_end is None or r.period_end >= start]
    chosen = latest_revisions(refs)
    ledger = _ledger("shareholding", isin)
    out: dict[str, Any] = {"isin": isin, "filings": len(refs), "parsed": 0, "skipped": 0, "saved": 0, "errors": []}
    download = download or _download
    for ref in chosen:
        if ref.url in ledger or (ref.period_end in have and not (ref.meta or {}).get("revised")):
            out["skipped"] += 1
            continue
        try:
            summary = xs.parse_and_save(download(ref), isin, ref.url, kind="shareholding")
            out["parsed"] += 1
            out["saved"] += summary.saved
            ledger[ref.url] = {"at": now_utc().isoformat(), "saved": summary.saved}
        except Exception as exc:
            log.warning("shareholding %s of %s failed: %s", ref.url, isin, exc)
            out["errors"].append(f"{ref.url}: {type(exc).__name__}: {exc}"[:300])
    _save_ledger("shareholding", isin, ledger)
    if not refs:  # NSE has no XBRL list for this company: summary table instead
        syms = nse_symbols([isin])
        if syms:
            out["summary_table"] = ex.sync_shareholding(syms, years=years)
    return out


# --------------------------------------------------------------------------- documents


def document_refs(isin: str, doc_types: Sequence[str], *, years: int | None = None,
                  max_per_type: int | None = None) -> list[FilingRef]:
    """Filing links of one company for ``doc_types`` (newest first per type)."""
    from stockintel.calendar_engine.engine import announcement_period, ist_date
    from stockintel.markets.india import exchange_service as ex

    years = get_settings().universe.history_years if years is None else years
    start = today_ist().replace(year=today_ist().year - years)
    refs: list[FilingRef] = []
    if DocType.ANNUAL_REPORT.value in doc_types:
        ars = [r for r in ex.list_annual_reports(isin) if r.period_end is None or r.period_end >= start]
        ars.sort(key=lambda r: r.period_end or date.min, reverse=True)
        refs += ars[:max_per_type] if max_per_type else ars
    ann_types = [t for t in doc_types if t != DocType.ANNUAL_REPORT.value]
    with session_scope() as s:
        company = s.execute(select(m.Company).where(m.Company.isin == isin)).scalar_one_or_none()
        if company is None:
            return refs
        fy = company.fy_end_month or 3
        if ann_types:
            anns = s.execute(
                select(m.Announcement).where(
                    m.Announcement.company_id == company.id, m.Announcement.classified_type.in_(ann_types),
                    m.Announcement.attachment_url.is_not(None),
                    m.Announcement.announced_at >= datetime.combine(start, datetime.min.time(), tzinfo=UTC))
                .order_by(m.Announcement.announced_at.desc())
            ).scalars().all()
            per_type: dict[str, int] = {}
            for a in anns:
                if max_per_type and per_type.get(a.classified_type, 0) >= max_per_type:
                    continue
                per_type[a.classified_type] = per_type.get(a.classified_type, 0) + 1
                txt = f"{a.subject or ''} {a.body or ''}"
                pe = None
                if a.classified_type in (DocType.TRANSCRIPT.value, DocType.PRESENTATION.value):
                    pe = announcement_period("transcript", txt, ist_date(a.announced_at), fy)
                refs.append(FilingRef(url=a.attachment_url, doc_type=a.classified_type, source=a.exchange.lower(),
                                      isin=isin, symbol=a.symbol, title=(a.subject or "")[:300],
                                      published_at=a.announced_at, period_end=pe,
                                      period_type="Q" if pe else None,
                                      meta={"announcement_id": a.id, "exchange_ref": a.exchange_ref}))
        if DocType.RATING_RATIONALE.value in doc_types:
            ras = s.execute(
                select(m.RatingAction).where(m.RatingAction.company_id == company.id,
                                             m.RatingAction.rationale_url.is_not(None),
                                             m.RatingAction.action_date >= start)
                .order_by(m.RatingAction.action_date.desc())
            ).scalars().all()
            seen: set[str] = {r.url for r in refs}
            n = 0
            for ra in ras:
                src = CRA_SOURCES.get((ra.agency or "").lower())
                if not src or ra.rationale_url in seen or (max_per_type and n >= max_per_type):
                    continue
                seen.add(ra.rationale_url)
                n += 1
                refs.append(FilingRef(url=ra.rationale_url, doc_type=DocType.RATING_RATIONALE.value, source=src,
                                      isin=isin, title=f"{ra.agency} rating rationale {ra.action_date}",
                                      published_at=datetime.combine(ra.action_date, datetime.min.time(), tzinfo=UTC),
                                      meta={"rating_action_id": ra.id}))
    return refs


def parsed_urls(urls: Sequence[str]) -> set[str]:
    """URLs that are already stored as parsed documents."""
    if not urls:
        return set()
    with session_scope() as s:
        return set(s.execute(select(m.Document.source_url).where(
            m.Document.source_url.in_(list(urls)), m.Document.parse_status == ParseStatus.PARSED.value)).scalars())


def _process_or_alternate(ref: FilingRef, isin: str, process: Callable[..., Any]) -> Any:
    """Process a filing; an annual report that is incomplete at one exchange comes from the other one."""
    from stockintel.documents.fetch import IncompleteFile
    from stockintel.markets.india import exchange_service as ex

    try:
        return process(ref, isin)
    except IncompleteFile:
        other = ex.alternate_annual_report(ref, isin) if ref.doc_type == DocType.ANNUAL_REPORT.value else None
        if other is None:
            raise
        log.warning("%s is incomplete; using %s", ref.url, other.url)
        return process(other, isin)


def process_documents(isin: str, doc_types: Sequence[str] | None = None, *, years: int | None = None,
                      max_per_type: int | None = None, storage: Storage | None = None,
                      process: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Download + parse documents of one company (annual reports, transcripts, presentations, rating
    rationales). Stops when free disk space falls below ``storage.disk_guard_min_free_gb``."""
    from stockintel.documents.service import process_document

    process = process or process_document
    storage = storage or Storage()
    types = list(doc_types or DEFAULT_DOC_TYPES)
    refs = document_refs(isin, types, years=years, max_per_type=max_per_type)
    known = parsed_urls([r.url for r in refs])
    out: dict[str, Any] = {"isin": isin, "refs": len(refs), "known": 0, "processed": 0, "duplicate": 0,
                           "skipped": 0, "failed": 0, "new_document_ids": [], "errors": []}
    for ref in refs:
        if ref.url in known:
            out["known"] += 1
            continue
        if not storage.has_space():
            out["stopped"] = f"disk guard: {storage.free_gb():.1f} GB free"
            log.warning("process_documents(%s) stopped: %s", isin, out["stopped"])
            break
        try:
            res = _process_or_alternate(ref, isin, process)
        except Exception as exc:
            log.warning("document %s of %s failed: %s", ref.url, isin, exc)
            out["failed"] += 1
            out["errors"].append(f"{ref.url}: {type(exc).__name__}: {exc}"[:300])
            continue
        status = getattr(res, "status", "failed")
        out[status] = out.get(status, 0) + 1
        if status == "processed" and res.document_id:
            out["new_document_ids"].append(res.document_id)
            out["new_document_ids"] += list(getattr(res, "related_document_ids", []) or [])
    return out


# --------------------------------------------------------------------------- LLM extraction


def load_extractors() -> dict[str, type]:
    """Import every module of ``stockintel.extract`` so that all extractors register themselves."""
    import stockintel.extract as pkg
    from stockintel.extract import base

    base._load_builtin()
    for info in pkgutil.iter_modules(pkg.__path__):
        if info.name in ("base", "cli", "eval", "evidence") or info.name.startswith("_"):
            continue
        try:
            importlib.import_module(f"stockintel.extract.{info.name}")
        except Exception:  # a half-written module of a parallel work package
            log.warning("could not import extractor module %s", info.name, exc_info=True)
    return dict(base.EXTRACTORS)


def extractors_for(doc_type: str, modules: Sequence[str] | None = None) -> list[str]:
    return sorted(name for name, cls in load_extractors().items()
                  if doc_type in getattr(cls, "doc_types", ()) and (not modules or name in modules))


def llm_available(llm: Any = None) -> bool:
    try:
        if llm is None:
            from stockintel.llm.gateway import get_llm

            llm = get_llm()
        return bool(llm.is_available("extract"))
    except Exception as exc:
        log.info("LLM check failed: %s", exc)
        return False


def document_info(document_id: int) -> tuple[str, int | None, str] | None:
    """(doc_type, company_id, parse_status) of a document, or None."""
    with session_scope() as s:
        doc = s.get(m.Document, document_id)
        return None if doc is None else (doc.doc_type, doc.company_id, doc.parse_status)


def run_extractors(document_id: int, modules: Sequence[str] | None = None, *, llm: Any = None) -> dict[str, Any]:
    """Run every registered extractor for the document's type and store validated facts.

    When the LLM server does not answer, nothing runs and ``status`` = ``llm_unavailable``
    (the task raises ``LLMNotReady`` so that Procrastinate retries later)."""
    from stockintel.extract.base import ExtractionInput, get_extractor, persist_facts
    from stockintel.llm.gateway import LLMUnavailable

    info = document_info(document_id)
    if info is None:
        return {"document_id": document_id, "status": "missing"}
    doc_type, company_id, parse_status = info
    if parse_status != ParseStatus.PARSED.value:
        return {"document_id": document_id, "status": f"not parsed ({parse_status})"}
    names = extractors_for(doc_type, modules)
    out: dict[str, Any] = {"document_id": document_id, "doc_type": doc_type, "extractors": names, "facts": {},
                           "errors": []}
    if not names:
        out["status"] = "no extractor"
        return out
    if llm is None:
        from stockintel.llm.gateway import get_llm

        try:
            llm = get_llm()
        except Exception as exc:
            log.warning("LLM gateway not usable: %s", exc)
            out["status"] = "llm_unavailable"
            return out
    if not llm_available(llm):
        log.warning("LLM server is not available: extraction of document %s waits for a retry", document_id)
        out["status"] = "llm_unavailable"
        return out
    for name in names:
        try:
            with session_scope() as s:
                inp = ExtractionInput.from_db(s, document_id)
                result = get_extractor(name).run(inp, llm)
                n = persist_facts(s, result, company_id=company_id, document_id=document_id) if company_id else 0
            out["facts"][name] = n
            out["errors"] += result.errors[:5]
        except LLMUnavailable:
            out["status"] = "llm_unavailable"
            return out
        except Exception as exc:
            log.exception("extractor %s on document %s failed", name, document_id)
            out["errors"].append(f"{name}: {type(exc).__name__}: {exc}"[:300])
    out["status"] = "done"
    return out


def pending_llm_documents(limit: int = 200, session: Any = None) -> list[dict[str, Any]]:
    """Parsed documents of deep-tier companies without extracted facts (newest first)."""
    q = text("""
        SELECT d.id, c.isin, c.tier, c.is_watchlist, d.doc_type
        FROM document d JOIN company c ON c.id = d.company_id
        WHERE d.parse_status = 'parsed' AND d.doc_type = ANY(:types)
          AND (c.tier = 'C' OR c.in_pilot OR c.is_watchlist)
          AND NOT EXISTS (SELECT 1 FROM extracted_fact f WHERE f.document_id = d.id
                          AND NOT (f.model LIKE ANY(:non_llm)))
        ORDER BY c.is_watchlist DESC, d.published_at DESC NULLS LAST
        LIMIT :lim""")
    params = {"types": list(LLM_DOC_TYPES), "lim": limit, "non_llm": list(NON_LLM_MODELS)}
    if session is not None:
        rows = session.execute(q, params).all()
    else:
        with session_scope() as s:
            rows = s.execute(q, params).all()
    return [{"document_id": r[0], "isin": r[1], "doc_type": r[4], "priority_key": priority_key(r[2], r[3])}
            for r in rows]


# --------------------------------------------------------------------------- analytics


def compute_metrics(isin: str) -> dict[str, Any]:
    from stockintel.analytics import fin_service

    recs = fin_service.compute_metrics(isin)
    return {"isin": isin, "metrics": len(recs)}


def compute_peers(isins: Iterable[str] | None = None) -> dict[str, Any]:
    """All metrics + peer percentiles (weekly)."""
    from stockintel.analytics import fin_service

    isins = list(isins) if isins is not None else [c["isin"] for c in deep_tier_companies()]
    return jsonable(fin_service.compute_all(isins))


def run_management(isin: str) -> Any:
    return jsonable(call_optional("stockintel.analytics.management_service", "run_management", isin))


def run_business(isin: str) -> Any:
    return jsonable(call_optional("stockintel.analytics.business_service", "run_business", isin))


def score_all(as_of: date | str | None = None) -> Any:
    return jsonable(call_optional("stockintel.scoring.service", "score_all", as_of_date(as_of)))


def update_tiers(as_of: date | str | None = None) -> Any:
    return jsonable(call_optional("stockintel.scoring.service", "update_tiers", as_of_date(as_of)))


def build_report(isin: str, as_of: date | str | None = None) -> Any:
    return jsonable(call_optional("stockintel.reports.service", "build_company_report", isin, as_of_date(as_of)))


def build_reports(as_of: date | str | None = None, isins: Iterable[str] | None = None) -> dict[str, Any]:
    isins = list(isins) if isins is not None else [c["isin"] for c in deep_tier_companies()]
    out: dict[str, Any] = {"companies": len(isins), "ok": 0, "errors": {}}
    for isin in isins:
        try:
            res = build_report(isin, as_of)
            if isinstance(res, dict) and "skipped" in res:
                return {**out, **res}
            out["ok"] += 1
        except Exception as exc:
            log.exception("report of %s failed", isin)
            out["errors"][isin] = f"{type(exc).__name__}: {exc}"[:300]
    return out


def weekly_digest(as_of: date | str | None = None) -> Any:
    return jsonable(call_optional("stockintel.reports.service", "build_weekly_digest", as_of_date(as_of)))


def discover_thirdparty(isin: str) -> Any:
    return jsonable(call_optional("stockintel.thirdparty.service", "discover", isin))


def as_of_date(v: date | str | None) -> date:
    return as_date(v) or today_ist()


# --------------------------------------------------------------------------- risk data


def _risk(name: str, **kwargs: Any) -> dict[str, Any]:
    from stockintel.markets.india import risk_service as rs

    res = getattr(rs, name)(**kwargs)
    return jsonable(res)


def sync_sebi(days: int = 7) -> dict[str, Any]:
    return _risk("sync_sebi_orders", since=today_ist() - timedelta(days=days))


def sync_exchange_fines() -> dict[str, Any]:
    return _risk("sync_exchange_fines")


def sync_surveillance() -> dict[str, Any]:
    return _risk("sync_surveillance")


def sync_amfi() -> dict[str, Any]:
    return _risk("sync_amfi_categories")


def sync_ratings(isins: Sequence[str] | None = None) -> dict[str, Any]:
    return _risk("sync_ratings", isins=list(isins) if isins else None)


def sync_ibbi(days: int = 30, isins: Sequence[str] | None = None) -> dict[str, Any]:
    return _risk("sync_ibbi", since=today_ist() - timedelta(days=days), isins=list(isins) if isins else None)


def sync_news(isins: Sequence[str] | None = None, days: int = 2) -> dict[str, Any]:
    return _risk("sync_news", isins=list(isins) if isins else None, days=days)


def sync_pledges() -> dict[str, Any]:
    from stockintel.markets.india import exchange_service as ex

    return ex.sync_pledges()


def sync_insider_trades(days: int = 7) -> dict[str, Any]:
    from stockintel.markets.india import exchange_service as ex

    t = today_ist()
    return ex.sync_insider_trades(t - timedelta(days=days), t)


def sync_market_deals() -> dict[str, Any]:
    from stockintel.markets.india import exchange_service as ex

    return ex.sync_market_deals()


# --------------------------------------------------------------------------- operations


def find_pg_dump() -> str | None:
    exe = shutil.which("pg_dump")
    if exe:
        return exe
    try:
        import pgserver

        for name in ("pg_dump.exe", "pg_dump"):
            cand = Path(pgserver.__file__).parent / "pginstall" / "bin" / name
            if cand.exists():
                return str(cand)
    except ImportError:
        pass
    return None


def prune_backups(folder: Path, keep: int = KEEP_BACKUPS) -> list[str]:
    files = sorted(folder.glob("stockintel-*.dump"), key=lambda p: p.name, reverse=True)
    removed = []
    for p in files[keep:]:
        p.unlink(missing_ok=True)
        removed.append(p.name)
    return removed


def backup_database(keep: int = KEEP_BACKUPS, *, pg_dump: str | None = None,
                    run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    """``pg_dump -Fc`` into ``DATA_ROOT/backups`` (keep the newest ``keep``). Skips when pg_dump is missing."""
    from stockintel.core.db import libpq_conninfo

    exe = pg_dump or find_pg_dump()
    if not exe:
        log.warning("pg_dump not found: backup skipped")
        return {"status": "skipped", "reason": "pg_dump not found"}
    folder = Storage().backups_dir
    folder.mkdir(parents=True, exist_ok=True)
    storage = Storage()
    if not storage.has_space():
        return {"status": "skipped", "reason": f"disk guard: {storage.free_gb():.1f} GB free"}
    target = folder / f"stockintel-{datetime.now().strftime('%Y%m%d-%H%M%S')}.dump"
    t0 = time.monotonic()
    proc = run([exe, "-Fc", "-Z", "6", "-f", str(target), "--dbname", libpq_conninfo()],
               capture_output=True, text=True, timeout=3600)
    if proc.returncode != 0:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"pg_dump failed ({proc.returncode}): {(proc.stderr or '')[:500]}")
    size = target.stat().st_size if target.exists() else 0
    return {"status": "ok", "file": str(target), "mb": round(size / 1e6, 1), "seconds": round(time.monotonic() - t0, 1),
            "removed": prune_backups(folder, keep)}


def disk_guard() -> dict[str, Any]:
    """Record free disk space as source ``disk`` (website health page); warn below the limit."""
    from stockintel.core import repository as repo

    storage = Storage()
    free = storage.free_gb()
    limit = get_settings().storage.disk_guard_min_free_gb
    ok = free >= limit
    if not ok:
        log.warning("Low disk space: %.1f GB free (limit %.1f GB); downloads stop", free, limit)
    try:
        with session_scope() as s:
            repo.record_source_health(s, "disk", ok, None if ok else f"{free:.1f} GB free (limit {limit} GB)")
    except Exception:
        log.debug("could not record disk health", exc_info=True)
    return {"free_gb": round(free, 2), "limit_gb": limit, "ok": ok}


def cleanup(cache_days: int = 14, job_days: int = 30) -> dict[str, Any]:
    """Delete old HTTP-cache files and old finished queue jobs."""
    cache = Storage().cache_dir
    cutoff = time.time() - cache_days * 86400
    removed = 0
    if cache.exists():
        for p in cache.rglob("*"):
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
                removed += 1
    jobs = 0
    try:
        with session_scope() as s:
            jobs = s.execute(text("""
                DELETE FROM procrastinate_jobs j WHERE j.status IN ('succeeded', 'cancelled', 'aborted')
                AND NOT EXISTS (SELECT 1 FROM procrastinate_events e WHERE e.job_id = j.id
                                AND e.at > now() - make_interval(days => :d))"""), {"d": job_days}).rowcount
    except Exception as exc:
        log.warning("old job cleanup failed: %s", exc)
    return {"cache_files_removed": removed, "jobs_removed": jobs}


def queue_counts() -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(text(
            "SELECT queue_name, status, count(*) FROM procrastinate_jobs GROUP BY 1, 2 ORDER BY 1, 2")).all()
    return [{"queue": q, "status": st, "count": n} for q, st, n in rows]


def failed_jobs(limit: int = 20) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(text(
            "SELECT id, task_name, args, attempts FROM procrastinate_jobs WHERE status = 'failed' "
            "ORDER BY id DESC LIMIT :n"), {"n": limit}).all()
    return [{"id": r[0], "task": r[1], "args": r[2], "attempts": r[3]} for r in rows]


# --------------------------------------------------------------------------- bootstrap


@dataclasses.dataclass
class StepLog:
    name: str
    seconds: float = 0.0
    ok: int = 0
    failed: int = 0
    result: Any = None
    errors: list[str] = dataclasses.field(default_factory=list)


def _step(steps: list[StepLog], name: str, fn: Callable[[], Any]) -> StepLog:
    log.info("bootstrap: %s ...", name)
    st = StepLog(name)
    t0 = time.monotonic()
    try:
        st.result = jsonable(fn())
        st.ok = 1
    except Exception as exc:
        log.exception("bootstrap step %s failed", name)
        st.failed = 1
        st.errors.append(f"{type(exc).__name__}: {exc}"[:300])
    st.seconds = round(time.monotonic() - t0, 1)
    log.info("bootstrap: %s done in %.1fs%s", name, st.seconds, " (FAILED)" if st.failed else "")
    steps.append(st)
    return st


def _per_company(steps: list[StepLog], name: str, isins: Sequence[str], fn: Callable[[str], Any]) -> StepLog:
    st = StepLog(name, result={})
    t0 = time.monotonic()
    for i, isin in enumerate(isins, 1):
        log.info("bootstrap: %s %d/%d %s", name, i, len(isins), isin)
        try:
            st.result[isin] = jsonable(fn(isin))
            st.ok += 1
        except Exception as exc:
            log.exception("bootstrap %s failed for %s", name, isin)
            st.failed += 1
            st.errors.append(f"{isin}: {type(exc).__name__}: {exc}"[:300])
    st.seconds = round(time.monotonic() - t0, 1)
    log.info("bootstrap: %s done in %.1fs (%d ok, %d failed)", name, st.seconds, st.ok, st.failed)
    steps.append(st)
    return st


BOOTSTRAP_STEPS = ("companies", "industries", "prices", "announcements", "calendar", "results_xbrl", "shareholding",
                   "documents", "risk", "metrics", "llm", "management", "business", "scores", "tiers", "reports")


def bootstrap_pilot(*, limit: int | None = None, price_days: int = 5, announcement_days: int = 30,
                    history_quarters: int | None = None, doc_types: Sequence[str] | None = None,
                    max_docs_per_type: int | None = 2, skip: Iterable[str] = (), sync_universe: bool = False,
                    isins: Sequence[str] | None = None) -> dict[str, Any]:
    """Fill everything for the pilot companies, in order, inline (no worker).

    ``limit`` = first N pilot companies; ``history_quarters`` limits XBRL / shareholding / documents
    history (default ``universe.history_years``). ``sync_universe`` also reloads the full NSE+BSE
    company master (normally it only loads the pilot file). Steps can be skipped by name
    (see ``BOOTSTRAP_STEPS``). Returns timings and failures per step."""
    skip = set(skip)
    steps: list[StepLog] = []
    t_all = time.monotonic()
    years = get_settings().universe.history_years
    if history_quarters is not None:
        years_f = history_quarters / 4.0
        from_date = today_ist() - timedelta(days=int(history_quarters * 91.5) + 1)
    else:
        years_f, from_date = float(years), None
    years_int = max(1, int(-(-years_f // 1)))

    if "companies" not in skip:
        def _companies() -> Any:
            from stockintel.core.universe import load_pilot_universe

            with session_scope() as s:
                n = load_pilot_universe(s)
            res: dict[str, Any] = {"pilot_loaded": n}
            if sync_universe:
                res["universe"] = sync_companies()
            return res
        _step(steps, "companies", _companies)

    companies = deep_tier_companies(isins=isins) if isins else [
        c for c in deep_tier_companies() if c["tier"] == "C" or c["watchlist"]]
    companies = companies[:limit] if limit else companies
    chosen = [c["isin"] for c in companies]
    symbols = [c["symbol"] for c in companies if c["symbol"]]
    log.info("bootstrap: %d companies: %s", len(chosen), ", ".join(symbols))

    if "industries" not in skip:
        _step(steps, "industries", lambda: sync_industries(symbols))
    if "prices" not in skip:
        _step(steps, "prices", lambda: sync_prices_range(price_days))
    if "announcements" not in skip:
        _step(steps, "announcements", lambda: sync_announcements(
            now_utc() - timedelta(days=announcement_days), symbols=nse_symbols(chosen)))
    if "calendar" not in skip:
        _step(steps, "calendar", lambda: refresh_calendar(isins=chosen, fetch=True, days_back=30, days_ahead=60))
    if "results_xbrl" not in skip:
        _per_company(steps, "results_xbrl", chosen,
                     lambda i: ingest_results_xbrl(i, from_date=from_date, years=years_int))
    if "shareholding" not in skip:
        _per_company(steps, "shareholding", chosen, lambda i: ingest_shareholding(i, years=years_int))
    new_docs: list[int] = []
    if "documents" not in skip:
        st = _per_company(steps, "documents", chosen, lambda i: process_documents(
            i, doc_types, years=years_int, max_per_type=max_docs_per_type))
        for res in (st.result or {}).values():
            new_docs += res.get("new_document_ids", []) if isinstance(res, dict) else []
    if "risk" not in skip:
        _step(steps, "risk:surveillance", sync_surveillance)
        _step(steps, "risk:sebi", lambda: sync_sebi(days=30))
        _step(steps, "risk:exchange_fines", sync_exchange_fines)
        _step(steps, "risk:ratings", lambda: sync_ratings(chosen))
        _step(steps, "risk:ibbi", lambda: sync_ibbi(days=30, isins=chosen))
        _step(steps, "risk:news", lambda: sync_news(chosen, days=7))
        _step(steps, "risk:pledges", sync_pledges)
    if "metrics" not in skip:
        _step(steps, "metrics", lambda: compute_peers(chosen))
    if "llm" not in skip:
        if llm_available():
            _per_company(steps, "llm_extract", [str(d) for d in new_docs], lambda d: run_extractors(int(d)))
        else:
            steps.append(StepLog("llm_extract", result={"skipped": "LLM server not available",
                                                        "documents_waiting": len(new_docs)}))
            log.warning("bootstrap: LLM not available; %d documents wait for extraction", len(new_docs))
    if "management" not in skip:
        _per_company(steps, "management", chosen, run_management)
    if "business" not in skip:
        _per_company(steps, "business", chosen, run_business)
    if "scores" not in skip:
        _step(steps, "scores", lambda: score_all())
    if "tiers" not in skip:
        _step(steps, "tiers", lambda: update_tiers())
    if "reports" not in skip:
        _step(steps, "reports", lambda: build_reports(isins=chosen))
    if "calendar" not in skip:
        _step(steps, "calendar:final", lambda: refresh_calendar(isins=chosen))
    total = round(time.monotonic() - t_all, 1)
    return {
        "companies": chosen,
        "seconds": total,
        "steps": [dataclasses.asdict(s) for s in steps],
        "failures": {s.name: s.errors for s in steps if s.failed},
    }


def summarize_bootstrap(result: dict[str, Any]) -> list[tuple[str, float, int, int, str]]:
    """(step, seconds, ok, failed, short note) rows for printing."""
    rows = []
    for s in result.get("steps", []):
        note = ""
        res = s.get("result")
        if isinstance(res, dict) and "skipped" in res:
            note = str(res["skipped"])
        elif s.get("errors"):
            note = s["errors"][0][:80]
        rows.append((s["name"], s["seconds"], s["ok"], s["failed"], note))
    return rows

