"""Procrastinate job queue (PostgreSQL-based, with cron schedules).

Define tasks on the shared blueprint ``bp``::

    from stockintel.jobs.app import bp, QUEUE_IO

    @bp.task(queue=QUEUE_IO, retry=3)
    def fetch_announcements(since: str) -> None: ...

``get_app()`` imports the task modules, builds the App with the real database connector and
binds the blueprint (namespace ``si``). Defer from code::

    app = get_app()
    with app.open():
        fetch_announcements.defer(since="2026-12-01", priority=PRIORITY["normal"])

Queues
* ``io``      downloads, parsing, structured data (several workers)
* ``llm``     anything that calls the local LLM (exactly one worker: one GPU)
* ``default`` light bookkeeping
"""

from __future__ import annotations

import functools
import importlib

import procrastinate

QUEUE_IO = "io"
QUEUE_LLM = "llm"
QUEUE_DEFAULT = "default"

# Higher runs first.
PRIORITY = {
    "watchlist": 40,
    "deep_tier": 30,
    "tier_b": 20,
    "normal": 10,
    "backfill": 0,
}

TASK_MODULES = ["stockintel.jobs.tasks", "stockintel.jobs.schedules"]
NAMESPACE = "si"

bp = procrastinate.Blueprint()


@functools.cache
def get_app() -> procrastinate.App:
    from stockintel.core.db import libpq_conninfo

    for module in TASK_MODULES:
        try:
            importlib.import_module(module)
        except ModuleNotFoundError as exc:
            if exc.name != module:
                raise
    app = procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=libpq_conninfo()))
    app.add_tasks_from(bp, namespace=NAMESPACE)
    return app
