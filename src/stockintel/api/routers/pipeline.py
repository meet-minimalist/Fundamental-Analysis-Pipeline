"""Pipeline health: sources, job queue, disk, LLM backlog."""

from __future__ import annotations

from fastapi import APIRouter

from stockintel.api import queries as q
from stockintel.api.deps import SessionDep
from stockintel.api.schemas import DiskInfo, FailedJob, JobCount, PipelineOut, SourceHealthOut
from stockintel.core.config import get_settings
from stockintel.core.logging import get_logger
from stockintel.core.storage import Storage

log = get_logger(__name__)
router = APIRouter(tags=["pipeline"])

LLM_QUEUE = "llm"  # same value as stockintel.jobs.app.QUEUE_LLM


def _disk() -> DiskInfo:
    settings = get_settings()
    storage = Storage()
    min_free = float(settings.storage.disk_guard_min_free_gb)
    try:
        free = round(storage.free_gb(), 2)
    except OSError as exc:
        log.warning("Cannot read free disk space: %s", exc)
        return DiskInfo(data_root=str(storage.root), free_gb=None, min_free_gb=min_free, ok=None)
    return DiskInfo(data_root=str(storage.root), free_gb=free, min_free_gb=min_free, ok=free >= min_free)


@router.get("/pipeline", response_model=PipelineOut)
def pipeline(session: SessionDep) -> PipelineOut:
    present = q.queue_table_present(session)
    jobs = q.job_counts(session) if present else []
    failed = q.recent_failed_jobs(session) if present else []
    backlog = sum(n for queue, status, n in jobs if queue == LLM_QUEUE and status == "todo")
    return PipelineOut(
        sources=[SourceHealthOut.model_validate(h) for h in q.source_health(session)],
        queue_table_present=present,
        jobs=[JobCount(queue=queue, status=status, count=n) for queue, status, n in jobs],
        recent_failed=[FailedJob(**f) for f in failed],
        llm_backlog=backlog,
        disk=_disk(),
        documents_by_status=q.documents_by_status(session),
        table_counts=q.table_counts(session),
    )
