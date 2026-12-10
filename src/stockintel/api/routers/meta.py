"""Filter choices for the screener and other pages."""

from __future__ import annotations

from fastapi import APIRouter

from stockintel.api import queries as q
from stockintel.api.deps import SessionDep
from stockintel.api.schemas import IndustryOption, MetaOut
from stockintel.core import contracts as c
from stockintel.core import models as m
from stockintel.core.config import load_yaml

router = APIRouter(tags=["meta"])

_SIZE_ORDER = ["large", "mid", "small", "micro"]


def _merge(known: list[str], present: list[str]) -> list[str]:
    return list(dict.fromkeys([*known, *present]))


@router.get("/meta", response_model=MetaOut)
def meta(session: SessionDep) -> MetaOut:
    try:
        config_pillars = list((load_yaml("scoring").get("pillars") or {}).keys())
    except FileNotFoundError:
        config_pillars = []
    present_pillars = [p for p in q.distinct_values(session, m.Score.pillar) if p != "total"]
    sizes = q.distinct_values(session, m.Company.size_category)
    return MetaOut(
        industries=[IndustryOption(level=lv, value=v, count=n) for lv, v, n in q.industry_options(session)],
        size_categories=[s for s in _SIZE_ORDER if s in sizes] + [s for s in sizes if s not in _SIZE_ORDER],
        tiers=_merge([t.value for t in c.Tier], q.distinct_values(session, m.Company.tier)),
        pillars=_merge(config_pillars, present_pillars),
        metrics=q.distinct_values(session, m.MetricValue.metric),
        severities=_merge([s.value for s in c.Severity], q.distinct_values(session, m.Flag.severity)),
        doc_types=_merge([d.value for d in c.DocType], q.distinct_values(session, m.Document.doc_type)),
        event_types=_merge(
            [e.value for e in c.EventType], q.distinct_values(session, m.ExpectedEvent.event_type)
        ),
        event_statuses=_merge(
            [e.value for e in c.EventStatus], q.distinct_values(session, m.ExpectedEvent.status)
        ),
        classified_types=q.distinct_values(session, m.Announcement.classified_type),
    )
