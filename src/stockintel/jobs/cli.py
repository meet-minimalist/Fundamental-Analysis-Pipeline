"""``stockintel jobs ...`` - workers, deferring jobs, running flows inline, pilot bootstrap, queue status."""

from __future__ import annotations

import inspect
import json
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="24x7 jobs: worker, defer, run, bootstrap, status.", no_args_is_help=True)
console = Console()


def parse_kv(items: list[str] | None) -> dict[str, Any]:
    """``key=value`` pairs; values are JSON when they parse (numbers, lists, true/false), else text."""
    out: dict[str, Any] = {}
    for item in items or []:
        if "=" not in item:
            raise typer.BadParameter(f"expected key=value, got {item!r}")
        key, raw = item.split("=", 1)
        try:
            out[key.strip()] = json.loads(raw)
        except ValueError:
            out[key.strip()] = raw
    return out


def run_async(coro_fn):
    """asyncio.run with a SelectorEventLoop on Windows (psycopg async cannot use the Proactor loop)."""
    import asyncio
    import os

    factory = asyncio.SelectorEventLoop if os.name == "nt" else None
    return asyncio.run(coro_fn(), loop_factory=factory)


async def recover_stalled_jobs(app_, queues: list[str] | None, seconds_since_heartbeat: float = 120) -> int:
    """Jobs left in 'doing' by a worker that was killed (Windows has no graceful stop) -> queued again.
    Call with an open app."""
    n = 0
    try:
        for q in queues or [None]:
            for job in await app_.job_manager.get_stalled_jobs(queue=q, seconds_since_heartbeat=seconds_since_heartbeat):
                await app_.job_manager.retry_job(job)
                n += 1
    except Exception as exc:  # never block the worker start
        console.print(f"[yellow]stalled-job check failed: {exc}[/yellow]")
    return n


@app.command()
def worker(
    queues: str = typer.Option("io,default", "--queues", help="Comma-separated: io, llm, default (empty = all)"),
    concurrency: int = typer.Option(4, "--concurrency"),
    name: str | None = typer.Option(None, "--name"),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="--no-wait: stop when the queues are empty"),
) -> None:
    """Run a Procrastinate worker (it also defers the periodic cron tasks)."""
    from stockintel.jobs.app import get_app

    qs = [q.strip() for q in queues.split(",") if q.strip()] or None
    console.print(f"Worker: queues={qs or 'all'} concurrency={concurrency}")
    app_ = get_app()

    async def main() -> None:
        async with app_.open_async():
            n = await recover_stalled_jobs(app_, qs)
            if n:
                console.print(f"{n} stalled jobs of stopped workers put back in the queue")
            await app_.run_worker_async(queues=qs, concurrency=concurrency,
                                        name=name or f"worker-{'-'.join(qs or ['all'])}", wait=wait)

    from stockintel.core.power import keep_awake

    try:
        with keep_awake():
            run_async(main)
    except KeyboardInterrupt:
        console.print("Worker stopped.")


@app.command()
def defer(
    task: str = typer.Argument(..., help="Task name, for example sync_prices or ingest_results_xbrl"),
    args: list[str] | None = typer.Argument(None, help="key=value arguments"),
    priority: str = typer.Option("normal", "--priority", help="watchlist | deep_tier | tier_b | normal | backfill | <int>"),
    lock: str | None = typer.Option(None, "--lock", help="Lock + queueing lock (default: none)"),
) -> None:
    """Put one job in the queue."""
    from stockintel.jobs import tasks
    from stockintel.jobs.app import get_app

    app_ = get_app()
    found = tasks.all_tasks()
    if task not in found:
        raise typer.BadParameter(f"unknown task {task!r}. Known: {', '.join(sorted(found))}")
    prio: str | int = int(priority) if priority.lstrip("-").isdigit() else priority
    with app_.open():
        job_id = tasks.defer_job(found[task], priority=prio, lock=lock, **parse_kv(args))
    console.print(f"job id: {job_id}" if job_id is not None else "[yellow]already queued[/yellow]")


FLOW_NAMES = (
    "sync_companies", "sync_industries", "sync_prices", "sync_prices_range", "sync_announcements",
    "sync_event_calendar", "refresh_calendar", "ingest_results_xbrl", "ingest_shareholding", "process_documents",
    "run_extractors", "compute_metrics", "compute_peers", "sync_sebi", "sync_exchange_fines", "sync_surveillance",
    "sync_amfi", "sync_ratings", "sync_ibbi", "sync_news", "sync_pledges", "sync_insider_trades", "sync_market_deals",
    "run_management", "run_business", "score_all", "update_tiers", "build_report", "build_reports", "weekly_digest",
    "discover_thirdparty", "backup_database", "disk_guard", "cleanup", "pending_llm_documents", "changed_companies",
    "new_announcement_work",
)


@app.command()
def run(
    flow: str = typer.Argument(..., help="Flow name (see --list)"),
    args: list[str] | None = typer.Argument(None, help="key=value arguments"),
) -> None:
    """Run one flow inline (no worker, no queue) and print its result."""
    from stockintel.jobs import flows

    if flow == "list" or flow not in FLOW_NAMES:
        if flow != "list":
            console.print(f"[red]unknown flow {flow!r}[/red]")
        for name in FLOW_NAMES:
            console.print(f"  {name}{inspect.signature(getattr(flows, name))}")
        raise typer.Exit(0 if flow == "list" else 2)
    result = getattr(flows, flow)(**parse_kv(args))
    console.print_json(json.dumps(flows.jsonable(result), default=str))


@app.command()
def bootstrap(
    pilot: bool = typer.Option(True, "--pilot/--no-pilot", help="Pilot / deep-tier companies"),
    limit: int | None = typer.Option(None, "--limit", help="Only the first N companies"),
    days: int = typer.Option(30, "--days", help="Announcements back this many days"),
    price_days: int = typer.Option(5, "--price-days", help="Prices for the last N trading days"),
    quarters: int | None = typer.Option(None, "--quarters", help="History depth in quarters (default: history_years)"),
    max_docs: int = typer.Option(2, "--max-docs", help="Documents per type and company (0 = all)"),
    skip: list[str] | None = typer.Option(None, "--skip", help="Skip a step (repeat): companies, prices, documents, ..."),
    isin: list[str] | None = typer.Option(None, "--isin", help="Exactly these companies"),
    sync_universe: bool = typer.Option(False, "--sync-universe", help="Also reload the full NSE+BSE company master"),
    out: str | None = typer.Option(None, "--out", help="Write the full JSON result to this file"),
) -> None:
    """Fill everything for the pilot companies in order (runs inline, with progress logs)."""
    from pathlib import Path

    from stockintel.jobs import flows

    if not pilot and not isin:
        raise typer.BadParameter("use --pilot or --isin")
    from stockintel.core.power import keep_awake

    with keep_awake():
        result = flows.bootstrap_pilot(limit=limit, price_days=price_days, announcement_days=days,
                                       history_quarters=quarters, max_docs_per_type=max_docs or None,
                                       skip=skip or (), sync_universe=sync_universe, isins=isin)
    table = Table("step", "seconds", "ok", "failed", "note")
    for name, secs, ok, failed, note in flows.summarize_bootstrap(result):
        table.add_row(name, f"{secs:.1f}", str(ok), str(failed), note)
    console.print(table)
    console.print(f"companies: {', '.join(result['companies'])}; total {result['seconds']:.1f}s")
    if out:
        Path(out).write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
        console.print(f"Result written to {out}")


@app.command()
def status(failed: int = typer.Option(10, "--failed", help="Also list this many failed jobs")) -> None:
    """Queue counts by queue and status, plus the latest failed jobs."""
    from stockintel.jobs import flows

    table = Table("queue", "status", "jobs")
    for r in flows.queue_counts():
        table.add_row(r["queue"], r["status"], str(r["count"]))
    console.print(table)
    if failed:
        rows = flows.failed_jobs(failed)
        if rows:
            t2 = Table("id", "task", "args", "attempts")
            for r in rows:
                t2.add_row(str(r["id"]), r["task"], json.dumps(r["args"])[:80], str(r["attempts"]))
            console.print(t2)


@app.command("tasks")
def list_tasks() -> None:
    """List tasks (queue) and periodic schedules (IST)."""
    from stockintel.jobs import schedules, tasks

    t = Table("task", "queue")
    for name, task in sorted(tasks.all_tasks().items()):
        t.add_row(name, task.queue)
    console.print(t)
    s = Table("periodic id", "cron (Asia/Kolkata)")
    for pid, cron in schedules.SCHEDULES.items():
        s.add_row(pid, cron)
    console.print(s)
