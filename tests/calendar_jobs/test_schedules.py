"""Periodic tasks and task configuration (offline: the app is built but never opened)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import croniter
import pytest
from procrastinate.exceptions import AlreadyEnqueued

from stockintel.jobs import schedules, tasks
from stockintel.jobs.app import PRIORITY, get_app


@pytest.fixture(scope="module")
def app():
    return get_app()


def test_cron_strings_parse_and_fire_in_ist():
    for pid, cron in schedules.SCHEDULES.items():
        assert croniter.croniter.is_valid(cron), pid
    start = datetime(2026, 12, 11, 7, 50, tzinfo=ZoneInfo("Asia/Kolkata"))
    nxt = croniter.croniter(schedules.SCHEDULES["announcements_day"], start).get_next(datetime)
    assert (nxt.hour, nxt.minute) == (8, 0)
    nxt = croniter.croniter(schedules.SCHEDULES["evening_market"], start).get_next(datetime)
    assert (nxt.hour, nxt.minute) == (19, 0)


def test_every_schedule_has_a_periodic_task(app):
    registered = {pid: pt for (_, pid), pt in app.periodic_registry.periodic_tasks.items()}
    assert set(registered) == set(schedules.SCHEDULES)
    for pid, pt in registered.items():
        assert pt.cron == schedules.SCHEDULES[pid]
        assert str(pt.tzinfo) == "Asia/Kolkata"
        assert pt.task.name in app.tasks


def test_required_tasks_exist_with_queues(app):
    names = {n.split(":")[-1]: t for n, t in app.tasks.items()}
    required = ["sync_companies", "sync_industries", "sync_prices", "sync_announcements", "sync_event_calendar",
                "refresh_calendar", "ingest_results_xbrl", "ingest_shareholding", "process_documents",
                "run_extractors", "compute_metrics", "sync_sebi", "sync_exchange_fines", "sync_surveillance",
                "sync_amfi", "sync_ratings", "sync_ibbi", "sync_news", "run_management", "run_business", "score_all",
                "update_tiers", "build_reports", "weekly_digest", "discover_thirdparty", "backup_database",
                "disk_guard"]
    for n in required:
        assert n in names, n
    assert names["run_extractors"].queue == "llm"
    assert names["run_management"].queue == "llm" and names["run_business"].queue == "llm"
    assert names["ingest_results_xbrl"].queue == "io" and names["sync_announcements"].queue == "io"
    assert names["sync_announcements"].queueing_lock == "sync_announcements"
    assert names["run_extractors"].retry_strategy.max_attempts == 48


class _FakeTask:
    name = "si:fake"

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.opts: dict = {}
        self.kwargs: dict = {}

    def configure(self, **opts):
        self.opts = opts
        return self

    def defer(self, **kwargs):
        if self.fail:
            raise AlreadyEnqueued("dup")
        self.kwargs = kwargs
        return 42


def test_defer_job_sets_priority_and_locks():
    t = _FakeTask()
    assert tasks.defer_job(t, priority="watchlist", lock="xbrl:INE0CALJ0001", isin="INE0CALJ0001") == 42
    assert t.opts == {"priority": PRIORITY["watchlist"], "lock": "xbrl:INE0CALJ0001",
                      "queueing_lock": "xbrl:INE0CALJ0001"}
    assert tasks.defer_job(_FakeTask(fail=True), lock="x") is None


def test_fan_out_uses_company_priority_and_backfill():
    t = _FakeTask()
    seen = []
    t.configure = lambda **o: seen.append(o) or t  # type: ignore[method-assign]
    comps = [{"isin": "INE0CALJ0001", "priority_key": "watchlist"}, {"isin": "INE0CALJ0002", "priority_key": "tier_b"}]
    assert tasks.fan_out(t, comps) == 2
    assert [o["priority"] for o in seen] == [PRIORITY["watchlist"], PRIORITY["tier_b"]]
    assert seen[0]["lock"] == "fake:INE0CALJ0001"
    seen.clear()
    tasks.fan_out(t, comps, backfill=True)
    assert {o["priority"] for o in seen} == {PRIORITY["backfill"]}


def test_cron_announcements_defers_sync(monkeypatch):
    got = {}
    monkeypatch.setattr(schedules, "defer_job", lambda task, **kw: got.update(task=task, **kw) or 1)
    ts = int(datetime(2026, 12, 11, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")).timestamp())
    out = schedules.cron_announcements(ts)
    assert got["task"] is tasks.sync_announcements and got["lock"] == "sync_announcements"
    assert out["since"].startswith("2026-12-11T02:30")  # 10:00 IST - 2 h, in UTC


def test_cron_weekly_backfill_uses_backfill_priority(monkeypatch):
    from stockintel.jobs import flows

    monkeypatch.setattr(flows, "deep_tier_companies", lambda limit=None, isins=None: [
        {"isin": "INE0CALJ0001", "priority_key": "deep_tier"}])
    calls = []
    monkeypatch.setattr(schedules, "fan_out", lambda task, comps, **kw: calls.append((task.name, kw)) or 1)
    schedules.cron_weekly_backfill(0)
    assert all(kw.get("backfill") for _, kw in calls) and len(calls) == 4
