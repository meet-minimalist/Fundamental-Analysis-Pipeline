"""Read-only view of scoring weights, red-flag rules and main settings."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from stockintel.api import queries as q
from stockintel.api.deps import SessionDep
from stockintel.api.schemas import CompanyBrief, ComponentWeight, PillarWeight, RedFlagRule, SettingsOut
from stockintel.core.config import get_settings, load_yaml

router = APIRouter(tags=["settings"])


def _yaml(name: str) -> dict[str, Any]:
    try:
        return load_yaml(name)
    except FileNotFoundError:
        return {}


@router.get("/settings", response_model=SettingsOut)
def settings_view(session: SessionDep) -> SettingsOut:
    scoring = _yaml("scoring")
    redflags = _yaml("redflags")
    pillars = []
    for name, spec in (scoring.get("pillars") or {}).items():
        spec = spec or {}
        comps = [
            ComponentWeight(name=c, direction=(v or {}).get("direction"), weight=(v or {}).get("weight"))
            for c, v in (spec.get("components") or {}).items()
        ]
        pillars.append(PillarWeight(name=name, weight=spec.get("weight"), components=comps))
    rules = [
        RedFlagRule(
            id=rid,
            severity=(r or {}).get("severity", "warning"),
            title=(r or {}).get("title"),
            params=(r or {}).get("params") or {},
        )
        for rid, r in (redflags.get("rules") or {}).items()
    ]
    s = get_settings()
    return SettingsOut(
        pillars=pillars,
        min_peers=scoring.get("min_peers"),
        shortlist=scoring.get("shortlist") or {},
        redflag_rules=rules,
        universe=s.universe.model_dump(),
        storage=s.storage.model_dump(),
        watchlist=[CompanyBrief.model_validate(c) for c in q.watchlist_companies(session)],
    )
