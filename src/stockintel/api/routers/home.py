"""Home page: alerts, top ideas, filings due this week."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Query

from stockintel.api import convert
from stockintel.api import queries as q
from stockintel.api.deps import SessionDep
from stockintel.api.schemas import HomeOut, HomeStats

router = APIRouter(tags=["home"])


@router.get("/home", response_model=HomeOut)
def home(*, limit: Annotated[int, Query(ge=1, le=100)] = 10, session: SessionDep) -> HomeOut:
    shortlist = q.shortlist_settings()
    exclude = list(shortlist.get("exclude_if_flag_severity") or ["exclude"])
    ideas, _ = q.screen_companies(
        session,
        q.ScreenParams(
            score_min=-1e9,  # only companies with a total score
            exclude_severity=exclude,
            sort="total_score",
            order="desc",
            page_size=limit,
        ),
    )
    today = q.today_local()
    due = q.calendar_events(
        session,
        date_from=today,
        date_to=today + timedelta(days=7),
        statuses=["expected", "announced"],
        event_types=[],
        watchlist=None,
        limit=200,
    )
    overdue = q.calendar_events(
        session, date_from=None, date_to=None, statuses=["overdue"], event_types=[], watchlist=None, limit=50
    )
    stats = q.home_stats(session)
    return HomeOut(
        alerts=[convert.flag_out(f, c) for f, c in q.newest_open_flags(session, limit)],
        top_ideas=[convert.screen_row(r) for r in ideas],
        due_this_week=[convert.calendar_item(e, c) for e, c in due],
        overdue=[convert.calendar_item(e, c) for e, c in overdue],
        stats=HomeStats(
            companies=stats["companies"],
            pilot=stats["pilot"],
            watchlist=stats["watchlist"],
            reports=stats["reports"],
            open_flags=convert.flag_counts(stats["open_flags"]),
        ),
        min_total_score=shortlist.get("min_total_score"),
    )
