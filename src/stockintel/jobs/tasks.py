"""Procrastinate tasks (on the shared blueprint ``bp``; namespace ``si``).

* Queue ``io`` for downloads, parsing and structured data; queue ``llm`` for anything that calls
  the local LLM (one worker); queue ``default`` for light bookkeeping.
* Every task is a thin wrapper around a function in ``stockintel.jobs.flows`` (idempotent).
* Per-company jobs are deferred with ``defer_job``: a ``lock`` (no two runs of the same company job
  at once) and a ``queueing_lock`` (no second copy waiting in the queue), and a priority from
  ``jobs.app.PRIORITY`` (watchlist > deep tier > tier B > normal > backfill).
* Arguments are JSON values: dates as ISO strings.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from procrastinate import RetryStrategy
from procrastinate.exceptions import AlreadyEnqueued

from stockintel.core.logging import get_logger
from stockintel.jobs import flows
from stockintel.jobs.app import PRIORITY, QUEUE_DEFAULT, QUEUE_IO, QUEUE_LLM, bp

log = get_logger(__name__)

# io: 3 retries after 5 s, 25 s, 125 s (sources often fail for a short time)
RETRY_IO = RetryStrategy(max_attempts=4, exponential_wait=5)
# llm: when the LLM server is down, try again every 30 minutes for one day
RETRY_LLM = RetryStrategy(max_attempts=48, wait=1800, retry_exceptions={flows.LLMNotReady, ConnectionError})
RETRY_LIGHT = RetryStrategy(max_attempts=2, wait=60)


def _done(name: str, result: Any) -> Any:
    text = json.dumps(flows.jsonable(result), default=str)
    log.info("task %s: %s", name, text[:600])
    return result


def defer_job(task: Any, *, priority: str | int = "normal", lock: str | None = None,
              schedule_in: dict[str, int] | None = None, **kwargs: Any) -> int | None:
    """Defer ``task`` once: returns the job id, or None when the same job already waits in the queue."""
    prio = PRIORITY[priority] if isinstance(priority, str) else int(priority)
    opts: dict[str, Any] = {"priority": prio}
    if lock:
        opts["lock"] = lock
        opts["queueing_lock"] = lock
    if schedule_in:
        opts["schedule_in"] = schedule_in
    try:
        return task.configure(**opts).defer(**kwargs)
    except AlreadyEnqueued:
        log.debug("%s already queued (%s)", task.name, lock)
        return None


def fan_out(task: Any, companies: Iterable[dict[str, Any]], *, backfill: bool = False,
            key: str | None = None, **kwargs: Any) -> int:
    """Defer ``task(isin=..., **kwargs)`` for each company with its priority. Returns jobs deferred."""
    n = 0
    base = key or task.name.split(":")[-1]
    for c in companies:
        prio = "backfill" if backfill else c.get("priority_key", "normal")
        if defer_job(task, priority=prio, lock=f"{base}:{c['isin']}", isin=c["isin"], **kwargs) is not None:
            n += 1
    log.info("deferred %d %s jobs", n, base)
    return n


def _company(isin: str) -> dict[str, Any]:
    found = flows.deep_tier_companies(isins=[isin])
    return found[0] if found else {"isin": isin, "priority_key": "normal"}


# --------------------------------------------------------------------------- universe and market data


@bp.task(name="sync_companies", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_companies",
         queueing_lock="sync_companies")
def sync_companies() -> Any:
    return _done("sync_companies", flows.sync_companies())


@bp.task(name="sync_industries", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_industries",
         queueing_lock="sync_industries")
def sync_industries(symbols: list[str] | None = None) -> Any:
    return _done("sync_industries", flows.sync_industries(symbols))


@bp.task(name="sync_prices", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_prices")
def sync_prices(trade_date: str | None = None) -> Any:
    return _done("sync_prices", flows.sync_prices(trade_date))


@bp.task(name="sync_announcements", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_announcements",
         queueing_lock="sync_announcements")
def sync_announcements(since: str | None = None, hours: float = 2.0, follow_up: bool = True) -> Any:
    """Fetch new announcements; then queue XBRL / document work for deep-tier companies that filed."""
    started = flows.now_utc()
    res = flows.sync_announcements(since, hours=hours)
    if follow_up:
        res["follow_up"] = queue_announcement_work(started)
    return _done("sync_announcements", res)


def queue_announcement_work(since: Any) -> dict[str, int]:
    """Defer per-company jobs for new filings (results -> XBRL, shareholding, documents)."""
    work = flows.new_announcement_work(since)
    n = {"results": 0, "shareholding": 0, "documents": 0}
    for isin, actions in work.items():
        c = _company(isin)
        prio = c.get("priority_key", "normal")
        if "results" in actions:
            # XBRL is often filed some hours after the results PDF: try now and again in 6 hours.
            n["results"] += defer_job(ingest_results_xbrl, priority=prio, lock=f"xbrl:{isin}", isin=isin,
                                      years=1) is not None
            defer_job(ingest_results_xbrl, priority=prio, lock=f"xbrl-later:{isin}", schedule_in={"hours": 6},
                      isin=isin, years=1)
        if "shareholding" in actions:
            n["shareholding"] += defer_job(ingest_shareholding, priority=prio, lock=f"shp:{isin}", isin=isin,
                                           years=1) is not None
        doc_types = sorted(a.split(":", 1)[1] for a in actions if a.startswith("documents:"))
        if doc_types:
            n["documents"] += defer_job(process_documents, priority=prio, lock=f"docs:{isin}", isin=isin,
                                        doc_types=doc_types, years=1) is not None
    if any(n.values()):
        defer_job(refresh_calendar, priority="normal", lock="refresh_calendar", schedule_in={"minutes": 30})
    return n


@bp.task(name="sync_event_calendar", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_event_calendar",
         queueing_lock="sync_event_calendar")
def sync_event_calendar(days_back: int = 7, days_ahead: int = 45) -> Any:
    return _done("sync_event_calendar", flows.sync_event_calendar(days_back, days_ahead))


@bp.task(name="refresh_calendar", queue=QUEUE_DEFAULT, retry=RETRY_LIGHT, lock="refresh_calendar")
def refresh_calendar(fetch: bool = False) -> Any:
    return _done("refresh_calendar", flows.refresh_calendar(fetch=fetch))


@bp.task(name="sync_pledges", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_pledges", queueing_lock="sync_pledges")
def sync_pledges() -> Any:
    return _done("sync_pledges", flows.sync_pledges())


@bp.task(name="sync_insider_trades", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_insider_trades",
         queueing_lock="sync_insider_trades")
def sync_insider_trades(days: int = 7) -> Any:
    return _done("sync_insider_trades", flows.sync_insider_trades(days))


@bp.task(name="sync_market_deals", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_market_deals",
         queueing_lock="sync_market_deals")
def sync_market_deals() -> Any:
    return _done("sync_market_deals", flows.sync_market_deals())


# --------------------------------------------------------------------------- per-company ingestion


@bp.task(name="ingest_results_xbrl", queue=QUEUE_IO, retry=RETRY_IO)
def ingest_results_xbrl(isin: str, years: int | None = None, from_date: str | None = None) -> Any:
    res = flows.ingest_results_xbrl(isin, years=years, from_date=from_date)
    if res.get("facts_saved"):
        defer_job(compute_metrics, priority=_company(isin).get("priority_key", "normal"), lock=f"metrics:{isin}",
                  isin=isin)
    return _done("ingest_results_xbrl", res)


@bp.task(name="ingest_shareholding", queue=QUEUE_IO, retry=RETRY_IO)
def ingest_shareholding(isin: str, years: int | None = None) -> Any:
    return _done("ingest_shareholding", flows.ingest_shareholding(isin, years=years))


@bp.task(name="process_documents", queue=QUEUE_IO, retry=RETRY_IO)
def process_documents(isin: str, doc_types: list[str] | None = None, years: int | None = None,
                      max_per_type: int | None = None) -> Any:
    res = flows.process_documents(isin, doc_types, years=years, max_per_type=max_per_type)
    prio = _company(isin).get("priority_key", "normal")
    for doc_id in res.get("new_document_ids", []):
        defer_job(run_extractors, priority=prio, lock=f"extract:{doc_id}", document_id=doc_id)
    return _done("process_documents", res)


@bp.task(name="run_extractors", queue=QUEUE_LLM, retry=RETRY_LLM)
def run_extractors(document_id: int, modules: list[str] | None = None) -> Any:
    res = flows.run_extractors(document_id, modules)
    if res.get("status") == "llm_unavailable":
        log.warning("run_extractors(%s): LLM server not available; the job is retried in 30 minutes", document_id)
        raise flows.LLMNotReady(f"LLM not available for document {document_id}")
    return _done("run_extractors", res)


@bp.task(name="compute_metrics", queue=QUEUE_IO, retry=RETRY_LIGHT)
def compute_metrics(isin: str) -> Any:
    return _done("compute_metrics", flows.compute_metrics(isin))


@bp.task(name="compute_peers", queue=QUEUE_IO, retry=RETRY_LIGHT, lock="compute_peers", queueing_lock="compute_peers")
def compute_peers() -> Any:
    return _done("compute_peers", flows.compute_peers())


# --------------------------------------------------------------------------- risk data


@bp.task(name="sync_sebi", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_sebi", queueing_lock="sync_sebi")
def sync_sebi(days: int = 7) -> Any:
    return _done("sync_sebi", flows.sync_sebi(days))


@bp.task(name="sync_exchange_fines", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_exchange_fines",
         queueing_lock="sync_exchange_fines")
def sync_exchange_fines() -> Any:
    return _done("sync_exchange_fines", flows.sync_exchange_fines())


@bp.task(name="sync_surveillance", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_surveillance",
         queueing_lock="sync_surveillance")
def sync_surveillance() -> Any:
    return _done("sync_surveillance", flows.sync_surveillance())


@bp.task(name="sync_amfi", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_amfi", queueing_lock="sync_amfi")
def sync_amfi() -> Any:
    return _done("sync_amfi", flows.sync_amfi())


@bp.task(name="sync_ratings", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_ratings", queueing_lock="sync_ratings")
def sync_ratings(isins: list[str] | None = None) -> Any:
    return _done("sync_ratings", flows.sync_ratings(isins))


@bp.task(name="sync_ibbi", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_ibbi", queueing_lock="sync_ibbi")
def sync_ibbi(days: int = 30) -> Any:
    return _done("sync_ibbi", flows.sync_ibbi(days))


@bp.task(name="sync_news", queue=QUEUE_IO, retry=RETRY_IO, lock="sync_news", queueing_lock="sync_news")
def sync_news(days: int = 2) -> Any:
    return _done("sync_news", flows.sync_news(None, days))


# --------------------------------------------------------------------------- analysis (LLM queue)


@bp.task(name="run_management", queue=QUEUE_LLM, retry=RETRY_LIGHT)
def run_management(isin: str) -> Any:
    return _done("run_management", flows.run_management(isin))


@bp.task(name="run_business", queue=QUEUE_LLM, retry=RETRY_LIGHT)
def run_business(isin: str) -> Any:
    return _done("run_business", flows.run_business(isin))


@bp.task(name="discover_thirdparty", queue=QUEUE_LLM, retry=RETRY_LIGHT)
def discover_thirdparty(isin: str) -> Any:
    return _done("discover_thirdparty", flows.discover_thirdparty(isin))


# --------------------------------------------------------------------------- scores and reports


@bp.task(name="score_all", queue=QUEUE_IO, retry=RETRY_LIGHT, lock="score_all", queueing_lock="score_all")
def score_all(as_of: str | None = None) -> Any:
    return _done("score_all", flows.score_all(as_of))


@bp.task(name="update_tiers", queue=QUEUE_IO, retry=RETRY_LIGHT, lock="update_tiers", queueing_lock="update_tiers")
def update_tiers(as_of: str | None = None) -> Any:
    return _done("update_tiers", flows.update_tiers(as_of))


@bp.task(name="build_report", queue=QUEUE_LLM, retry=RETRY_LIGHT)
def build_report(isin: str, as_of: str | None = None) -> Any:
    return _done("build_report", flows.build_report(isin, as_of))


@bp.task(name="build_reports", queue=QUEUE_DEFAULT, retry=RETRY_LIGHT, lock="build_reports",
         queueing_lock="build_reports")
def build_reports(as_of: str | None = None) -> Any:
    """Fan out one report job per deep-tier company (report narratives use the LLM)."""
    as_of = as_of or flows.today_ist().isoformat()
    return _done("build_reports", {"deferred": fan_out(build_report, flows.deep_tier_companies(), as_of=as_of)})


@bp.task(name="weekly_digest", queue=QUEUE_LLM, retry=RETRY_LIGHT, lock="weekly_digest", queueing_lock="weekly_digest")
def weekly_digest(as_of: str | None = None) -> Any:
    return _done("weekly_digest", flows.weekly_digest(as_of))


# --------------------------------------------------------------------------- operations


@bp.task(name="backup_database", queue=QUEUE_DEFAULT, retry=RETRY_LIGHT, lock="backup_database",
         queueing_lock="backup_database")
def backup_database(keep: int = flows.KEEP_BACKUPS) -> Any:
    return _done("backup_database", flows.backup_database(keep))


@bp.task(name="disk_guard", queue=QUEUE_DEFAULT, lock="disk_guard", queueing_lock="disk_guard")
def disk_guard() -> Any:
    return _done("disk_guard", flows.disk_guard())


@bp.task(name="cleanup", queue=QUEUE_DEFAULT, retry=RETRY_LIGHT, lock="cleanup", queueing_lock="cleanup")
def cleanup(cache_days: int = 14, job_days: int = 30) -> Any:
    return _done("cleanup", flows.cleanup(cache_days, job_days))


# --------------------------------------------------------------------------- registry for the CLI


def all_tasks() -> dict[str, Any]:
    """Short task name -> task object (all tasks defined in this module)."""
    out = {}
    for obj in list(globals().values()):
        if hasattr(obj, "defer") and hasattr(obj, "configure") and hasattr(obj, "queue"):
            out[obj.name.split(":")[-1]] = obj
    return out

