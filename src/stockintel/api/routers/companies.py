"""Company list / screener and company-page endpoints."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, time
from typing import Annotated, Literal

from fastapi import APIRouter, Body, HTTPException, Query

from stockintel.analytics.splits import price_divisors
from stockintel.api import convert
from stockintel.api import queries as q
from stockintel.api import schemas as s
from stockintel.api.deps import CompanyDep, SessionDep
from stockintel.api.params import parse_ranges, split_values
from stockintel.core.config import load_yaml

router = APIRouter(prefix="/companies", tags=["companies"])

_PERIOD_PREFERENCE = ["Q", "FY", "H", "9M", "I", "TTM"]
_TONE_MODULE = "management_tone"
_RESOLVED = ("met", "partly_met", "missed", "dropped")


def _pillar_weights() -> dict[str, float]:
    try:
        pillars = load_yaml("scoring").get("pillars") or {}
    except FileNotFoundError:
        return {}
    return {name: float(p.get("weight")) for name, p in pillars.items() if p and p.get("weight") is not None}


# --------------------------------------------------------------------------- list / screener


@router.get("", response_model=s.ScreenResult)
def list_companies(
    *,
    session: SessionDep,
    q_: Annotated[str | None, Query(alias="q", description="Text in name, ISIN or symbol")] = None,
    industry: Annotated[
        list[str] | None, Query(description="Industry at any level (repeat or comma-separate)")
    ] = None,
    size: Annotated[list[str] | None, Query(description="Size category: large, mid, small, micro")] = None,
    tier: Annotated[list[str] | None, Query(description="Tier: A, B, C")] = None,
    pilot: Annotated[bool | None, Query()] = None,
    watchlist: Annotated[bool | None, Query()] = None,
    score_min: Annotated[float | None, Query(description="Minimum total score")] = None,
    score_max: Annotated[float | None, Query(description="Maximum total score")] = None,
    pillar: Annotated[list[str] | None, Query(description="Pillar score range name:min:max (repeat)")] = None,
    metric: Annotated[list[str] | None, Query(description="Metric range name:min:max (repeat)")] = None,
    flag: Annotated[list[str] | None, Query(description="Has an open flag of this severity")] = None,
    no_flag: Annotated[list[str] | None, Query(description="Has no open flag of this severity")] = None,
    cols: Annotated[list[str] | None, Query(description="Extra metric columns to return")] = None,
    sort: Annotated[
        str, Query(description="name | total_score | market_cap | score:<pillar> | ...")
    ] = "total_score",
    order: Annotated[Literal["asc", "desc"], Query()] = "desc",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 50,
) -> s.ScreenResult:
    params = q.ScreenParams(
        q=q_,
        industries=split_values(industry),
        sizes=split_values(size),
        tiers=split_values(tier),
        pilot=pilot,
        watchlist=watchlist,
        score_min=score_min,
        score_max=score_max,
        pillars=parse_ranges(pillar),
        metrics=parse_ranges(metric),
        flag_severity=split_values(flag),
        exclude_severity=split_values(no_flag),
        columns=split_values(cols),
        sort=sort,
        order=order,
        page=page,
        page_size=page_size,
    )
    try:
        rows, total = q.screen_companies(session, params)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return s.ScreenResult(
        items=[convert.screen_row(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
        sort=sort,
        order=order,
    )


# --------------------------------------------------------------------------- overview


@router.get("/{isin}", response_model=s.CompanyOverview)
def company_overview(*, company: CompanyDep, session: SessionDep) -> s.CompanyOverview:
    row = q.company_row(session, company)
    scores = q.latest_pillar_scores(session, [company.id]).get(company.id, {})
    weights = _pillar_weights()
    order = list(weights) + sorted(p for p in scores if p not in weights and p != "total")
    pillars = [
        s.PillarScore(
            pillar=p, value=scores[p][0], as_of=scores[p][1], weight=weights.get(p), components=scores[p][2]
        )
        for p in order
        if p in scores
    ]
    metrics = q.latest_metrics(session, [company.id]).get(company.id, {})
    key_order = [k for k in q.KEY_METRICS if k in metrics] + sorted(
        k for k in metrics if k not in q.KEY_METRICS
    )
    key_metrics = [
        s.MetricPoint(
            metric=k,
            value=metrics[k][0],
            period_end=metrics[k][1],
            period_type=metrics[k][2],
            basis=metrics[k][3],
            peer_percentile=metrics[k][4],
        )
        for k in key_order
    ]
    price = None
    if row.price_date is not None and row.exchange:
        price = s.PriceInfo(
            exchange=row.exchange,
            trade_date=row.price_date,
            close=row.price,
            prev_close=row.prev_close,
            change_pct=row.change_pct,
        )
    hi, lo = q.price_stats(session, company.id, row.exchange)
    rep = q.latest_report(session, company.id)
    detail = s.CompanyDetail.model_validate(company)
    return s.CompanyOverview(
        company=detail,
        price=price,
        high_52w=hi,
        low_52w=lo,
        market_cap=row.market_cap,
        total_score=row.total_score,
        score_as_of=row.score_as_of,
        pillars=pillars,
        flags=convert.flag_counts(row.flags),
        key_metrics=key_metrics,
        latest_report=convert.report_out(rep, company) if rep else None,
        counts=q.record_counts(session, company.id),
    )


@router.get("/{isin}/prices", response_model=s.PriceSeries)
def company_prices(
    *,
    days: Annotated[
        int, Query(ge=0, le=20000, description="Calendar days back from the last trade; 0 = all")
    ] = 730,
    company: CompanyDep,
    session: SessionDep,
) -> s.PriceSeries:
    exchange, rows = q.price_series(session, company.id, days)
    div = price_divisors([(r.trade_date, r.open, r.close) for r in rows])  # splits and bonus issues
    return s.PriceSeries(
        exchange=exchange,
        points=[
            s.PricePoint(trade_date=r.trade_date, volume=r.volume,
                         close=None if r.close is None else round(r.close / div[r.trade_date], 2))
            for r in rows
        ],
    )


# --------------------------------------------------------------------------- financials, metrics


@router.get("/{isin}/financials", response_model=s.FinancialTable)
def company_financials(
    *,
    basis: Annotated[
        str | None, Query(description="standalone | consolidated (default: consolidated if present)")
    ] = None,
    statement: Annotated[str | None, Query(description="pl | bs | cf | segment | other (default pl)")] = None,
    period_type: Annotated[
        str | None, Query(description="Q | H | 9M | FY | I (default: Q if present)")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=60, description="Newest periods to show")] = 12,
    company: CompanyDep,
    session: SessionDep,
) -> s.FinancialTable:
    combos = q.financial_combos(session, company.id)
    available = [
        s.FinancialCombo(basis=b, statement=st, period_type=pt, periods=n) for b, st, pt, n in combos
    ]
    if not combos:
        return s.FinancialTable(
            basis=basis, statement=statement, period_type=period_type, periods=[], rows=[], available=[]
        )
    bases = {b for b, _, _, _ in combos}
    if basis is None:
        basis = "consolidated" if "consolidated" in bases else sorted(bases)[0]
    if statement is None:
        statements = [st for b, st, _, _ in combos if b == basis]
        statement = "pl" if "pl" in statements else (statements[0] if statements else "pl")
    if period_type is None:
        types = [pt for b, st, pt, _ in combos if b == basis and st == statement]
        ranked = [pt for pt in _PERIOD_PREFERENCE if pt in types] + sorted(
            t for t in types if t not in _PERIOD_PREFERENCE
        )
        period_type = ranked[0] if ranked else "Q"
    periods, rows, unit = q.financial_table(session, company.id, basis, statement, period_type, limit)
    return s.FinancialTable(
        basis=basis,
        statement=statement,
        period_type=period_type,
        unit=unit,
        periods=periods,
        rows=[s.FinancialRow(line_item=li, dimension=dim, values=vals) for li, dim, vals in rows],
        available=available,
    )


@router.get("/{isin}/metrics", response_model=s.MetricSeriesResult)
def company_metrics(
    *,
    names: Annotated[
        list[str] | None, Query(description="Metric names (repeat or comma-separate); default all")
    ] = None,
    basis: Annotated[str | None, Query()] = None,
    period_type: Annotated[str | None, Query()] = None,
    company: CompanyDep,
    session: SessionDep,
) -> s.MetricSeriesResult:
    available, series = q.metric_series(session, company.id, split_values(names) or None, basis, period_type)
    return s.MetricSeriesResult(
        available=available,
        series=[
            s.MetricSeries(
                metric=metric,
                basis=b,
                period_type=pt,
                points=[s.SeriesPoint(period_end=pe, value=v, peer_percentile=pct) for pe, v, pct in pts],
            )
            for metric, b, pt, pts in series
        ],
    )


@router.get("/{isin}/ownership", response_model=s.OwnershipOut)
def company_ownership(*, company: CompanyDep, session: SessionDep) -> s.OwnershipOut:
    data = q.ownership(session, company.id)
    return s.OwnershipOut(
        shareholding=[s.ShareholdingPoint.model_validate(r) for r in data["shareholding"]],
        pledges=[s.PledgePoint.model_validate(r) for r in data["pledges"]],
        insider_trades=[s.InsiderTradeOut.model_validate(r) for r in data["insider_trades"]],
        deals=[s.MarketDealOut.model_validate(r) for r in data["deals"]],
    )


# --------------------------------------------------------------------------- peers


@router.get("/{isin}/peers", response_model=s.PeersOut)
def company_peers(*, company: CompanyDep, session: SessionDep) -> s.PeersOut:
    field, value, ids = q.peer_group(session, company)
    present = {name for per in q.latest_metrics(session, ids).values() for name in per}
    metrics = [k for k in q.KEY_METRICS if k in present] or sorted(present)[:10]
    rows, _ = q.screen_companies(
        session,
        q.ScreenParams(company_ids=ids, columns=metrics, sort="market_cap", order="desc", page_size=500),
    )
    return s.PeersOut(
        group_field=field,
        group_value=value,
        metrics=metrics,
        items=[convert.screen_row(r, is_self=r.company.id == company.id) for r in rows],
    )


# --------------------------------------------------------------------------- management, people


@router.get("/{isin}/management", response_model=s.ManagementOut)
def company_management(*, company: CompanyDep, session: SessionDep) -> s.ManagementOut:
    guidance = q.guidance_rows(session, company.id)
    tone = q.extracted_facts(session, company.id, _TONE_MODULE)
    docs = q.doc_refs(
        session,
        [g.made_in_document_id for g in guidance]
        + [g.resolution_document_id for g in guidance]
        + [t.document_id for t in tone],
    )
    g_out = []
    for g in guidance:
        item = s.GuidanceOut.model_validate(g)
        item.document = convert.doc_ref(docs.get(g.made_in_document_id))
        item.resolution_document = convert.doc_ref(docs.get(g.resolution_document_id or -1))
        g_out.append(item)
    t_out = []
    for t in tone:
        item = s.ExtractedFactOut.model_validate(t)
        item.document = convert.doc_ref(docs.get(t.document_id))
        t_out.append(item)
    counts = Counter(g.status for g in guidance)
    resolved = sum(counts.get(k, 0) for k in _RESOLVED)
    hit_rate = (counts.get("met", 0) + 0.5 * counts.get("partly_met", 0)) / resolved if resolved else None
    return s.ManagementOut(guidance=g_out, status_counts=dict(counts), hit_rate=hit_rate, tone=t_out)


@router.get("/{isin}/people", response_model=list[s.PersonRoleOut])
def company_people(*, company: CompanyDep, session: SessionDep) -> list[s.PersonRoleOut]:
    pairs = q.people(session, company.id)
    person_ids = list({p.id for _, p in pairs})
    others = q.other_roles(session, person_ids, company.id)
    actions = q.person_regulatory(session, person_ids)
    today = q.today_local()
    out = []
    for role, person in pairs:
        out.append(
            s.PersonRoleOut(
                role_id=role.id,
                person_id=person.id,
                name=person.name,
                din=person.din,
                role=role.role,
                category=role.category,
                start_date=role.start_date,
                end_date=role.end_date,
                end_reason=role.end_reason,
                current=role.end_date is None or role.end_date >= today,
                profile=person.profile or {},
                other_roles=[
                    s.OtherRole(isin=i, name=n, role=r, current=cur)
                    for i, n, r, cur in others.get(person.id, [])
                ],
                regulatory_actions=[
                    s.RegulatoryActionOut.model_validate(a) for a in actions.get(person.id, [])
                ],
            )
        )
    return out


# --------------------------------------------------------------------------- flags, ratings, regulatory


@router.get("/{isin}/flags", response_model=list[s.FlagOut])
def company_flags(
    *,
    status: Annotated[str | None, Query(description="open | closed ... (default all)")] = None,
    company: CompanyDep,
    session: SessionDep,
) -> list[s.FlagOut]:
    return [convert.flag_out(f) for f in q.company_flags(session, company.id, status)]


@router.get("/{isin}/ratings", response_model=list[s.RatingOut])
def company_ratings(*, company: CompanyDep, session: SessionDep) -> list[s.RatingOut]:
    return [s.RatingOut.model_validate(r) for r in q.ratings(session, company.id)]


@router.get("/{isin}/regulatory", response_model=s.RegulatoryOut)
def company_regulatory(*, company: CompanyDep, session: SessionDep) -> s.RegulatoryOut:
    actions, surv = q.regulatory(session, company.id)
    return s.RegulatoryOut(
        actions=[s.RegulatoryActionOut.model_validate(a) for a in actions],
        surveillance=[s.SurveillanceOut.model_validate(x) for x in surv],
    )


# --------------------------------------------------------------------------- documents, timeline, reports


@router.get("/{isin}/documents", response_model=s.DocumentPage)
def company_documents(
    *,
    doc_type: Annotated[str | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 50,
    company: CompanyDep,
    session: SessionDep,
) -> s.DocumentPage:
    rows, total, types = q.documents(session, company.id, doc_type, page, page_size)
    return s.DocumentPage(
        items=[s.DocumentOut.model_validate(d) for d in rows],
        total=total,
        page=page,
        page_size=page_size,
        doc_types=types,
    )


@router.get("/{isin}/timeline", response_model=list[s.TimelineItem])
def company_timeline(
    *,
    limit: Annotated[int, Query(ge=1, le=2000)] = 200,
    company: CompanyDep,
    session: SessionDep,
) -> list[s.TimelineItem]:
    items: list[s.TimelineItem] = []
    for a in q.announcements_for(session, company.id, limit):
        items.append(
            s.TimelineItem(
                kind="announcement",
                at=a.announced_at,
                title=a.subject or a.category or "Announcement",
                type=a.classified_type or a.category,
                status="processed" if a.processed else None,
                url=a.attachment_url,
                document_id=a.document_id,
            )
        )
    for e in q.expected_events_for(session, company.id, limit):
        day = e.scheduled_date or e.due_date or e.period_end
        items.append(
            s.TimelineItem(
                kind="expected_event",
                at=datetime.combine(day, time(0), tzinfo=UTC),
                title=f"{e.event_type.replace('_', ' ').capitalize()} for period ending {e.period_end.isoformat()}",
                type=e.event_type,
                status=e.status,
                document_id=e.document_id,
            )
        )
    items.sort(key=lambda i: i.at, reverse=True)
    return items[:limit]


@router.get("/{isin}/reports", response_model=list[s.ReportOut])
def company_reports(*, company: CompanyDep, session: SessionDep) -> list[s.ReportOut]:
    rows, _ = q.reports(session, kind=None, isin=company.isin, q=None, page=1, page_size=500)
    return [convert.report_out(r, c) for r, c in rows]


# --------------------------------------------------------------------------- watchlist


@router.post("/{isin}/watchlist", response_model=s.WatchlistOut)
def toggle_watchlist(
    *,
    payload: Annotated[s.WatchlistIn | None, Body()] = None,
    company: CompanyDep,
    session: SessionDep,
) -> s.WatchlistOut:
    """Set ``is_watchlist`` (body ``{"watchlist": true|false}``) or toggle it (empty body)."""
    value = q.set_watchlist(session, company, payload.watchlist if payload else None)
    session.commit()
    return s.WatchlistOut(isin=company.isin, is_watchlist=value)
