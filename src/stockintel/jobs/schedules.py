"""Periodic (cron) tasks, Asia/Kolkata time. See docs/PLAN.md "Schedule (24x7, IST)".

Each cron task is short: it defers the real jobs (``stockintel.jobs.tasks``) with their own
retries, locks and priorities, so one slow source never blocks the schedule.

| periodic id            | cron (IST)          | work                                                         |
|------------------------|---------------------|--------------------------------------------------------------|
| announcements_day      | */15 8-22 * * *     | NSE + BSE announcements -> follow-up XBRL / document jobs     |
| announcements_night    | 0 0-7,23 * * *      | same, hourly at night                                        |
| morning                | 0 7 * * *           | company master, calendar refresh                             |
| evening_market         | 0 19 * * *          | prices, surveillance, pledges, insider, deals, event calendar, valuations |
| night_risk             | 0 22 * * *          | SEBI, exchange fines, ratings, news; metrics + scores of changed companies |
| llm_night              | 0 1 * * *           | LLM extraction backlog, management + business of changed deep-tier companies |
| backup                 | 30 2 * * *          | pg_dump (keep 14)                                            |
| disk_guard             | 5 * * * *           | free-disk check                                              |
| weekly_backfill        | 0 3 * * 6           | history: results XBRL, shareholding, annual reports (backfill priority) |
| weekly_sunday          | 0 4 * * 0           | peers, tiers, digest, reports, third-party search, IBBI, cleanup |
| monthly_industry       | 0 5 1 * *           | industry classification                                      |
| amfi_halfyear          | 0 6 5 1,7 *         | AMFI size categories (January / July list)                   |
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from stockintel.core.logging import get_logger
from stockintel.jobs import flows, tasks
from stockintel.jobs.app import QUEUE_DEFAULT, bp
from stockintel.jobs.tasks import defer_job, fan_out

log = get_logger(__name__)

TZ = "Asia/Kolkata"

# periodic_id -> cron (IST). Tests check that every entry has a periodic task.
SCHEDULES: dict[str, str] = {
    "announcements_day": "*/15 8-22 * * *",
    "announcements_night": "0 0-7,23 * * *",
    "morning": "0 7 * * *",
    "evening_market": "0 19 * * *",
    "night_risk": "0 22 * * *",
    "llm_night": "0 1 * * *",
    "backup": "30 2 * * *",
    "disk_guard": "5 * * * *",
    "weekly_backfill": "0 3 * * 6",
    "weekly_sunday": "0 4 * * 0",
    "monthly_industry": "0 5 1 * *",
    "amfi_halfyear": "0 6 5 1,7 *",
}


def _periodic(pid: str):
    return bp.periodic(cron=SCHEDULES[pid], periodic_id=pid, tzinfo=TZ)


def _ts(timestamp: int) -> datetime:
    return datetime.fromtimestamp(timestamp, tz=UTC)


def _log(name: str, out: dict[str, Any]) -> dict[str, Any]:
    log.info("cron %s: %s", name, out)
    return out


# --------------------------------------------------------------------------- announcements


@_periodic("announcements_night")
@_periodic("announcements_day")
@bp.task(name="cron_announcements", queue=QUEUE_DEFAULT, queueing_lock="cron_announcements")
def cron_announcements(timestamp: int) -> dict[str, Any]:
    """Announcements since 2 hours before this run (overlap is cheap: saves are upserts)."""
    since = (_ts(timestamp) - timedelta(hours=2)).isoformat()
    job = defer_job(tasks.sync_announcements, priority="watchlist", lock="sync_announcements", since=since)
    return _log("announcements", {"since": since, "job": job})


# --------------------------------------------------------------------------- daily


@_periodic("morning")
@bp.task(name="cron_morning", queue=QUEUE_DEFAULT, queueing_lock="cron_morning")
def cron_morning(timestamp: int) -> dict[str, Any]:
    return _log("morning", {
        "sync_companies": defer_job(tasks.sync_companies, lock="sync_companies"),
        "refresh_calendar": defer_job(tasks.refresh_calendar, lock="refresh_calendar"),
    })


@_periodic("evening_market")
@bp.task(name="cron_evening_market", queue=QUEUE_DEFAULT, queueing_lock="cron_evening_market")
def cron_evening_market(timestamp: int) -> dict[str, Any]:
    day = flows.today_ist().isoformat()
    out: dict[str, Any] = {
        "prices": defer_job(tasks.sync_prices, priority="deep_tier", lock=f"sync_prices:{day}", trade_date=day),
        "surveillance": defer_job(tasks.sync_surveillance, lock="sync_surveillance"),
        "pledges": defer_job(tasks.sync_pledges, lock="sync_pledges"),
        "insider": defer_job(tasks.sync_insider_trades, lock="sync_insider_trades"),
        "deals": defer_job(tasks.sync_market_deals, lock="sync_market_deals"),
        "event_calendar": defer_job(tasks.sync_event_calendar, lock="sync_event_calendar"),
        "refresh_calendar": defer_job(tasks.refresh_calendar, lock="refresh_calendar:evening",
                                      schedule_in={"minutes": 45}),
    }
    # valuations depend on today's prices: recompute metrics of the deep tier one hour later
    out["valuations"] = 0
    for c in flows.deep_tier_companies():
        out["valuations"] += defer_job(tasks.compute_metrics, priority=c["priority_key"],
                                       lock=f"compute_metrics:{c['isin']}", schedule_in={"hours": 1},
                                       isin=c["isin"]) is not None
    return _log("evening_market", out)


@_periodic("night_risk")
@bp.task(name="cron_night_risk", queue=QUEUE_DEFAULT, queueing_lock="cron_night_risk")
def cron_night_risk(timestamp: int) -> dict[str, Any]:
    out: dict[str, Any] = {
        "sebi": defer_job(tasks.sync_sebi, lock="sync_sebi"),
        "exchange_fines": defer_job(tasks.sync_exchange_fines, lock="sync_exchange_fines"),
        "ratings": defer_job(tasks.sync_ratings, lock="sync_ratings"),
        "news": defer_job(tasks.sync_news, lock="sync_news"),
    }
    changed = flows.changed_companies(_ts(timestamp) - timedelta(hours=24))
    companies = [c for c in flows.deep_tier_companies() if c["isin"] in set(changed)]
    out["changed"] = len(changed)
    out["metrics"] = fan_out(tasks.compute_metrics, companies)
    out["score_all"] = defer_job(tasks.score_all, lock="score_all", schedule_in={"minutes": 90})
    return _log("night_risk", out)


@_periodic("llm_night")
@bp.task(name="cron_llm_night", queue=QUEUE_DEFAULT, queueing_lock="cron_llm_night")
def cron_llm_night(timestamp: int) -> dict[str, Any]:
    """Fill the LLM queue: extraction backlog first, then management / business of changed companies."""
    out: dict[str, Any] = {"extract": 0}
    for d in flows.pending_llm_documents(limit=300):
        out["extract"] += defer_job(tasks.run_extractors, priority=d["priority_key"],
                                    lock=f"extract:{d['document_id']}", document_id=d["document_id"]) is not None
    changed = set(flows.changed_companies(_ts(timestamp) - timedelta(hours=24)))
    companies = [c for c in flows.deep_tier_companies() if c["isin"] in changed]
    out["management"] = fan_out(tasks.run_management, companies)
    out["business"] = fan_out(tasks.run_business, companies)
    return _log("llm_night", out)


@_periodic("backup")
@bp.task(name="cron_backup", queue=QUEUE_DEFAULT, queueing_lock="cron_backup")
def cron_backup(timestamp: int) -> dict[str, Any]:
    return _log("backup", {"backup": defer_job(tasks.backup_database, lock="backup_database")})


@_periodic("disk_guard")
@bp.task(name="cron_disk_guard", queue=QUEUE_DEFAULT, queueing_lock="cron_disk_guard")
def cron_disk_guard(timestamp: int) -> dict[str, Any]:
    return _log("disk_guard", flows.disk_guard())


# --------------------------------------------------------------------------- weekly / monthly


@_periodic("weekly_backfill")
@bp.task(name="cron_weekly_backfill", queue=QUEUE_DEFAULT, queueing_lock="cron_weekly_backfill")
def cron_weekly_backfill(timestamp: int) -> dict[str, Any]:
    """History backfill at the lowest priority (runs when the queue is idle)."""
    companies = flows.deep_tier_companies()
    return _log("weekly_backfill", {
        "results_xbrl": fan_out(tasks.ingest_results_xbrl, companies, backfill=True),
        "shareholding": fan_out(tasks.ingest_shareholding, companies, backfill=True),
        "annual_reports": fan_out(tasks.process_documents, companies, backfill=True, key="docs-ar",
                                  doc_types=["annual_report"]),
        "documents": fan_out(tasks.process_documents, companies, backfill=True, key="docs-other",
                             doc_types=["transcript", "presentation", "rating_rationale"]),
    })


@_periodic("weekly_sunday")
@bp.task(name="cron_weekly_sunday", queue=QUEUE_DEFAULT, queueing_lock="cron_weekly_sunday")
def cron_weekly_sunday(timestamp: int) -> dict[str, Any]:
    day = flows.today_ist().isoformat()
    companies = flows.deep_tier_companies()
    return _log("weekly_sunday", {
        "peers": defer_job(tasks.compute_peers, lock="compute_peers"),
        "score_all": defer_job(tasks.score_all, lock="score_all", schedule_in={"minutes": 60}, as_of=day),
        "update_tiers": defer_job(tasks.update_tiers, lock="update_tiers", schedule_in={"minutes": 90}, as_of=day),
        "reports": defer_job(tasks.build_reports, lock="build_reports", schedule_in={"minutes": 120}, as_of=day),
        "digest": defer_job(tasks.weekly_digest, lock="weekly_digest", schedule_in={"hours": 6}, as_of=day),
        "thirdparty": fan_out(tasks.discover_thirdparty, companies),
        "ibbi": defer_job(tasks.sync_ibbi, lock="sync_ibbi"),
        "cleanup": defer_job(tasks.cleanup, lock="cleanup"),
    })


@_periodic("monthly_industry")
@bp.task(name="cron_monthly_industry", queue=QUEUE_DEFAULT, queueing_lock="cron_monthly_industry")
def cron_monthly_industry(timestamp: int) -> dict[str, Any]:
    symbols = [c["symbol"] for c in flows.deep_tier_companies() if c["symbol"]]
    return _log("monthly_industry", {"industries": defer_job(tasks.sync_industries, lock="sync_industries",
                                                             symbols=symbols)})


@_periodic("amfi_halfyear")
@bp.task(name="cron_amfi", queue=QUEUE_DEFAULT, queueing_lock="cron_amfi")
def cron_amfi(timestamp: int) -> dict[str, Any]:
    return _log("amfi", {"amfi": defer_job(tasks.sync_amfi, lock="sync_amfi")})


CRON_TASKS = {
    "announcements_day": cron_announcements, "announcements_night": cron_announcements, "morning": cron_morning,
    "evening_market": cron_evening_market, "night_risk": cron_night_risk, "llm_night": cron_llm_night,
    "backup": cron_backup, "disk_guard": cron_disk_guard, "weekly_backfill": cron_weekly_backfill,
    "weekly_sunday": cron_weekly_sunday, "monthly_industry": cron_monthly_industry, "amfi_halfyear": cron_amfi,
}
