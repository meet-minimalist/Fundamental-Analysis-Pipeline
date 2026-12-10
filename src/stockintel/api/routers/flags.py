"""Red flags across all companies."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from stockintel.api import convert
from stockintel.api import queries as q
from stockintel.api.deps import SessionDep
from stockintel.api.params import split_values
from stockintel.api.schemas import FlagList

router = APIRouter(tags=["flags"])


@router.get("/flags", response_model=FlagList)
def flags(
    *,
    status: Annotated[str | None, Query(description="open (default) | closed | all")] = "open",
    severity: Annotated[list[str] | None, Query(description="exclude | warning | info")] = None,
    rule_id: Annotated[str | None, Query()] = None,
    q_: Annotated[str | None, Query(alias="q")] = None,
    watchlist: Annotated[bool | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 100,
    session: SessionDep,
) -> FlagList:
    rows, total, by_sev, by_rule = q.all_flags(
        session,
        status=None if status in (None, "", "all") else status,
        severity=split_values(severity),
        rule_id=rule_id,
        q=q_,
        watchlist=watchlist,
        page=page,
        page_size=page_size,
    )
    return FlagList(
        items=[convert.flag_out(f, c) for f, c in rows],
        total=total,
        page=page,
        page_size=page_size,
        by_severity=by_sev,
        by_rule=by_rule,
    )
