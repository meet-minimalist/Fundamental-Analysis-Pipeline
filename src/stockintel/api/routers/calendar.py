"""Filing calendar: expected events by date range and status."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from stockintel.api import convert
from stockintel.api import queries as q
from stockintel.api.deps import SessionDep
from stockintel.api.params import split_values
from stockintel.api.schemas import CalendarItem

router = APIRouter(tags=["calendar"])


@router.get("/calendar", response_model=list[CalendarItem])
def calendar(
    *,
    date_from: Annotated[date | None, Query(alias="from", description="Default: today - 7 days")] = None,
    date_to: Annotated[date | None, Query(alias="to", description="Default: today + 30 days")] = None,
    status: Annotated[
        list[str] | None, Query(description="expected | announced | received | processed | overdue")
    ] = None,
    event_type: Annotated[list[str] | None, Query()] = None,
    watchlist: Annotated[bool | None, Query()] = None,
    isin: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=5000)] = 1000,
    session: SessionDep,
) -> list[CalendarItem]:
    today = q.today_local()
    date_from = date_from or today - timedelta(days=7)
    date_to = date_to or today + timedelta(days=30)
    if date_to < date_from:
        raise HTTPException(status_code=422, detail="'to' is before 'from'")
    company_id = None
    if isin:
        company = q.get_company(session, isin)
        if company is None:
            return []
        company_id = company.id
    rows = q.calendar_events(
        session,
        date_from=date_from,
        date_to=date_to,
        statuses=split_values(status),
        event_types=split_values(event_type),
        watchlist=watchlist,
        company_id=company_id,
        limit=limit,
    )
    return [convert.calendar_item(e, c) for e, c in rows]
