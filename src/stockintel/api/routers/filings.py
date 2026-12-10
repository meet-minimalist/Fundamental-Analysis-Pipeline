"""Filings feed: latest exchange announcements."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query

from stockintel.api import convert
from stockintel.api import queries as q
from stockintel.api.deps import SessionDep
from stockintel.api.params import split_values
from stockintel.api.schemas import FilingList, FilingOut

router = APIRouter(tags=["filings"])


@router.get("/filings", response_model=FilingList)
def filings(
    *,
    type_: Annotated[
        list[str] | None, Query(alias="type", description="classified_type; 'unclassified' = none")
    ] = None,
    q_: Annotated[
        str | None, Query(alias="q", description="Text in subject, category, symbol or company")
    ] = None,
    since: Annotated[date | None, Query()] = None,
    watchlist: Annotated[bool | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 50,
    session: SessionDep,
) -> FilingList:
    rows, total, types = q.filings(
        session,
        types=split_values(type_),
        q=q_,
        since=since,
        watchlist=watchlist,
        page=page,
        page_size=page_size,
    )
    return FilingList(
        items=[
            FilingOut(
                id=a.id,
                company=convert.brief(c),
                exchange=a.exchange,
                symbol=a.symbol,
                category=a.category,
                subcategory=a.subcategory,
                subject=a.subject,
                announced_at=a.announced_at,
                attachment_url=a.attachment_url,
                classified_type=a.classified_type,
                document_id=a.document_id,
                parse_status=parse_status,
                processed=a.processed,
            )
            for a, c, parse_status in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
        types=types,
    )
