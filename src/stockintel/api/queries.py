"""Read queries for the website API (SQLAlchemy 2).

The API only reads the database, except ``set_watchlist``. Every function works on an empty
database and returns empty lists / ``None`` when data is missing.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import Select, and_, case, exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from stockintel.analytics.splits import price_divisors
from stockintel.core import models as m
from stockintel.core.config import get_settings, load_yaml
from stockintel.core.logging import get_logger

log = get_logger(__name__)

# Metrics that the overview and the peers table show first, when they exist.
# TODO(shared): move to config when the analytics package fixes its metric names.
KEY_METRICS: tuple[str, ...] = (
    "market_cap",
    "pe",
    "pb",
    "ev_ebitda",
    "dividend_yield",
    "fcf_yield",
    "roe",
    "roce",
    "roce_3y_avg",
    "ebitda_margin_ttm",
    "pat_margin_ttm",
    "revenue_yoy_ttm",
    "revenue_cagr_3y",
    "pat_cagr_3y",
    "debt_to_equity",
    "interest_coverage",
    "cfo_to_ebitda_3y",
    "piotroski_f",
    "altman_z",
    "beneish_m",
    "promoter_holding",
    "pledge_pct",
)

_PERIOD_TYPE_RANK = {"TTM": 0, "FY": 1, "D": 2, "Q": 3, "H": 4, "9M": 5, "I": 6}


def today_local() -> date:
    """Today's date in the configured time zone (IST by default)."""
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(get_settings().app.timezone)
    except Exception:  # missing tzdata
        tz = timezone(timedelta(hours=5, minutes=30))
    return datetime.now(tz).date()


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _period_rank(col):
    return case(
        *[(col == key, rank) for key, rank in _PERIOD_TYPE_RANK.items()],
        else_=9,
    )


# --------------------------------------------------------------------------- latest-value subqueries


def latest_score_sq(pillar: str, name: str | None = None):
    """Latest score of one pillar per company: (company_id, value, as_of)."""
    S = m.Score
    return (
        select(S.company_id, S.value, S.as_of)
        .where(S.pillar == pillar)
        .ext(distinct_on(S.company_id))
        .order_by(S.company_id, S.as_of.desc())
        .subquery(name)
    )


def latest_metric_sq(metric: str, name: str | None = None):
    """Latest value of one metric per company: (company_id, value, period_end).

    Preference: newest period, then consolidated basis, then TTM > FY > D > Q.
    """
    V = m.MetricValue
    return (
        select(V.company_id, V.value, V.period_end, V.peer_percentile)
        .where(V.metric == metric)
        .ext(distinct_on(V.company_id))
        .order_by(
            V.company_id,
            V.period_end.desc(),
            (V.basis == "consolidated").desc(),
            _period_rank(V.period_type),
        )
        .subquery(name)
    )


def latest_price_sq(name: str = "lp"):
    """Latest close per company (NSE preferred on the same day)."""
    P = m.PriceDaily
    return (
        select(P.company_id, P.exchange, P.trade_date, P.close, P.prev_close)
        .ext(distinct_on(P.company_id))
        .order_by(P.company_id, P.trade_date.desc(), (P.exchange == "NSE").desc())
        .subquery(name)
    )


def open_flag_counts_sq(name: str = "fc"):
    F = m.Flag
    return (
        select(
            F.company_id,
            func.count().filter(F.severity == "exclude").label("n_exclude"),
            func.count().filter(F.severity == "warning").label("n_warning"),
            func.count().filter(F.severity == "info").label("n_info"),
            func.count().label("n_total"),
        )
        .where(F.status == "open")
        .group_by(F.company_id)
        .subquery(name)
    )


# --------------------------------------------------------------------------- screener


@dataclass
class Range:
    name: str
    min: float | None = None
    max: float | None = None


def parse_range(spec: str) -> Range:
    """Parse ``name:min:max`` (min or max may be empty)."""
    parts = spec.split(":")
    if len(parts) == 1 or not parts[0]:
        raise ValueError(f"Range must look like name:min:max, got {spec!r}")
    name = parts[0].strip()
    lo = parts[1].strip() if len(parts) > 1 else ""
    hi = parts[2].strip() if len(parts) > 2 else ""
    return Range(name=name, min=float(lo) if lo else None, max=float(hi) if hi else None)


@dataclass
class ScreenParams:
    q: str | None = None
    industries: list[str] = field(default_factory=list)
    sizes: list[str] = field(default_factory=list)
    tiers: list[str] = field(default_factory=list)
    pilot: bool | None = None
    watchlist: bool | None = None
    score_min: float | None = None
    score_max: float | None = None
    pillars: list[Range] = field(default_factory=list)
    metrics: list[Range] = field(default_factory=list)
    flag_severity: list[str] = field(default_factory=list)  # has an open flag of these
    exclude_severity: list[str] = field(default_factory=list)  # has no open flag of these
    columns: list[str] = field(default_factory=list)  # extra metric columns
    sort: str = "total_score"
    order: str = "desc"
    page: int = 1
    page_size: int = 50
    isins: list[str] | None = None
    company_ids: list[int] | None = None


@dataclass
class CompanyRowData:
    company: m.Company
    total_score: float | None
    score_as_of: date | None
    exchange: str | None
    price: float | None
    price_date: date | None
    prev_close: float | None
    flags: dict[str, int]
    scores: dict[str, float | None] = field(default_factory=dict)
    metrics: dict[str, float | None] = field(default_factory=dict)

    @property
    def change_pct(self) -> float | None:
        if self.price is None or not self.prev_close:
            return None
        return (self.price / self.prev_close - 1.0) * 100.0

    @property
    def market_cap(self) -> float | None:
        if self.price is None or not self.company.shares_outstanding:
            return None
        return self.price * float(self.company.shares_outstanding)


def _range_where(col, r: Range) -> list[Any]:
    conds = [col.is_not(None)]
    if r.min is not None:
        conds.append(col >= r.min)
    if r.max is not None:
        conds.append(col <= r.max)
    return conds


def screen_companies(session: Session, p: ScreenParams) -> tuple[list[CompanyRowData], int]:
    """Filter, sort and page the company list. Returns (rows of this page, total count)."""
    C = m.Company
    total = latest_score_sq("total", "ts")
    price = latest_price_sq("lp")
    flags = open_flag_counts_sq("fc")

    stmt: Select = (
        select(
            C,
            total.c.value.label("total_score"),
            total.c.as_of.label("score_as_of"),
            price.c.exchange,
            price.c.close,
            price.c.trade_date,
            price.c.prev_close,
            func.coalesce(flags.c.n_exclude, 0).label("n_exclude"),
            func.coalesce(flags.c.n_warning, 0).label("n_warning"),
            func.coalesce(flags.c.n_info, 0).label("n_info"),
            func.coalesce(flags.c.n_total, 0).label("n_total"),
        )
        .outerjoin(total, total.c.company_id == C.id)
        .outerjoin(price, price.c.company_id == C.id)
        .outerjoin(flags, flags.c.company_id == C.id)
    )

    conds: list[Any] = []
    if p.isins is not None:
        conds.append(C.isin.in_(p.isins))
    if p.company_ids is not None:
        conds.append(C.id.in_(p.company_ids))
    if p.q:
        pat = f"%{_escape_like(p.q.strip())}%"
        conds.append(
            or_(
                C.name.ilike(pat, escape="\\"),
                C.isin.ilike(pat, escape="\\"),
                C.primary_symbol.ilike(pat, escape="\\"),
                exists().where(m.Listing.company_id == C.id, m.Listing.symbol.ilike(pat, escape="\\")),
            )
        )
    if p.industries:
        conds.append(
            or_(
                C.industry_basic.in_(p.industries),
                C.industry.in_(p.industries),
                C.industry_sector.in_(p.industries),
                C.industry_macro.in_(p.industries),
            )
        )
    if p.sizes:
        conds.append(C.size_category.in_(p.sizes))
    if p.tiers:
        conds.append(C.tier.in_(p.tiers))
    if p.pilot is not None:
        conds.append(C.in_pilot.is_(p.pilot))
    if p.watchlist is not None:
        conds.append(C.is_watchlist.is_(p.watchlist))
    if p.score_min is not None or p.score_max is not None:
        conds += _range_where(total.c.value, Range("total", p.score_min, p.score_max))
    if p.flag_severity:
        conds.append(
            exists().where(
                m.Flag.company_id == C.id, m.Flag.status == "open", m.Flag.severity.in_(p.flag_severity)
            )
        )
    if p.exclude_severity:
        conds.append(
            ~exists().where(
                m.Flag.company_id == C.id, m.Flag.status == "open", m.Flag.severity.in_(p.exclude_severity)
            )
        )

    sort_joined: dict[str, Any] = {}
    for i, r in enumerate(p.pillars):
        if r.name == "total":
            conds += _range_where(total.c.value, r)
            continue
        sq = latest_score_sq(r.name, f"ps{i}")
        stmt = stmt.join(sq, sq.c.company_id == C.id)
        conds += _range_where(sq.c.value, r)
        sort_joined[f"score:{r.name}"] = sq.c.value
    for i, r in enumerate(p.metrics):
        sq = latest_metric_sq(r.name, f"ms{i}")
        stmt = stmt.join(sq, sq.c.company_id == C.id)
        conds += _range_where(sq.c.value, r)
        sort_joined[f"metric:{r.name}"] = sq.c.value

    if conds:
        stmt = stmt.where(and_(*conds))

    # sort expression
    key = p.sort or "total_score"
    simple = {
        "name": C.name,
        "isin": C.isin,
        "symbol": C.primary_symbol,
        "industry": func.coalesce(C.industry_basic, C.industry, C.industry_sector),
        "size": C.size_category,
        "tier": C.tier,
        "total_score": total.c.value,
        "price": price.c.close,
        "change_pct": case(
            (price.c.prev_close > 0, (price.c.close / price.c.prev_close - 1) * 100), else_=None
        ),
        "market_cap": price.c.close * C.shares_outstanding,
        "flags": func.coalesce(flags.c.n_total, 0),
        "watchlist": C.is_watchlist,
    }
    if key in simple:
        sort_col = simple[key]
    elif key in sort_joined:
        sort_col = sort_joined[key]
    elif key.startswith("score:") and key[6:]:
        sq = latest_score_sq(key[6:], "sort_s")
        stmt = stmt.outerjoin(sq, sq.c.company_id == C.id)
        sort_col = sq.c.value
    elif key.startswith("metric:") and key[7:]:
        sq = latest_metric_sq(key[7:], "sort_m")
        stmt = stmt.outerjoin(sq, sq.c.company_id == C.id)
        sort_col = sq.c.value
    else:
        raise ValueError(f"Unknown sort key {key!r}")
    direction = sort_col.asc() if p.order == "asc" else sort_col.desc()

    count = session.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    page_size = max(1, min(p.page_size, 500))
    page = max(1, p.page)
    stmt = stmt.order_by(direction.nulls_last(), C.name.asc()).limit(page_size).offset((page - 1) * page_size)

    rows: list[CompanyRowData] = []
    for r in session.execute(stmt):
        rows.append(
            CompanyRowData(
                company=r[0],
                total_score=r.total_score,
                score_as_of=r.score_as_of,
                exchange=r.exchange,
                price=r.close,
                price_date=r.trade_date,
                prev_close=r.prev_close,
                flags={
                    "exclude": r.n_exclude,
                    "warning": r.n_warning,
                    "info": r.n_info,
                    "total": r.n_total,
                },
            )
        )
    ids = [row.company.id for row in rows]
    scores = latest_pillar_scores(session, ids)
    metric_names = list(dict.fromkeys([r.name for r in p.metrics] + list(p.columns)))
    metrics = latest_metrics(session, ids, metric_names) if metric_names else {}
    for row in rows:
        row.scores = {k: v[0] for k, v in scores.get(row.company.id, {}).items() if k != "total"}
        row.metrics = {name: metrics.get(row.company.id, {}).get(name, (None,))[0] for name in metric_names}
    return rows, count


def latest_pillar_scores(
    session: Session, company_ids: Sequence[int]
) -> dict[int, dict[str, tuple[float | None, date, dict[str, Any]]]]:
    """{company_id: {pillar: (value, as_of, components)}} with the latest row per pillar."""
    if not company_ids:
        return {}
    S = m.Score
    stmt = (
        select(S.company_id, S.pillar, S.value, S.as_of, S.components)
        .where(S.company_id.in_(list(company_ids)))
        .ext(distinct_on(S.company_id, S.pillar))
        .order_by(S.company_id, S.pillar, S.as_of.desc())
    )
    out: dict[int, dict[str, tuple[float | None, date, dict[str, Any]]]] = defaultdict(dict)
    for cid, pillar, value, as_of, comps in session.execute(stmt):
        out[cid][pillar] = (value, as_of, comps or {})
    return out


def latest_metrics(
    session: Session, company_ids: Sequence[int], names: Iterable[str] | None = None
) -> dict[int, dict[str, tuple[float | None, date, str, str, float | None]]]:
    """{company_id: {metric: (value, period_end, period_type, basis, peer_percentile)}}."""
    if not company_ids:
        return {}
    V = m.MetricValue
    stmt = select(
        V.company_id, V.metric, V.value, V.period_end, V.period_type, V.basis, V.peer_percentile
    ).where(V.company_id.in_(list(company_ids)))
    if names is not None:
        names = list(names)
        if not names:
            return {}
        stmt = stmt.where(V.metric.in_(names))
    stmt = stmt.ext(distinct_on(V.company_id, V.metric)).order_by(
        V.company_id,
        V.metric,
        V.period_end.desc(),
        (V.basis == "consolidated").desc(),
        _period_rank(V.period_type),
    )
    out: dict[int, dict[str, tuple]] = defaultdict(dict)
    for cid, metric, value, pe, pt, basis, pct in session.execute(stmt):
        out[cid][metric] = (value, pe, pt, basis, pct)
    return out


# --------------------------------------------------------------------------- company detail


def get_company(session: Session, isin: str) -> m.Company | None:
    return session.execute(select(m.Company).where(m.Company.isin == isin.upper())).scalar_one_or_none()


def company_row(session: Session, company: m.Company) -> CompanyRowData:
    rows, _ = screen_companies(session, ScreenParams(company_ids=[company.id], page_size=1))
    return rows[0]


def price_stats(session: Session, company_id: int, exchange: str | None) -> tuple[float | None, float | None]:
    """52-week high and low, adjusted for splits and bonus issues."""
    if exchange is None:
        return None, None
    P = m.PriceDaily
    last = session.execute(
        select(func.max(P.trade_date)).where(P.company_id == company_id, P.exchange == exchange)
    ).scalar()
    if last is None:
        return None, None
    rows = session.execute(
        select(P.trade_date, P.open, P.close, P.high, P.low).where(
            P.company_id == company_id, P.exchange == exchange, P.trade_date > last - timedelta(days=365),
            P.close.is_not(None)).order_by(P.trade_date)
    ).all()
    if not rows:
        return None, None
    div = price_divisors([(r.trade_date, r.open, r.close) for r in rows])
    hi = max((r.high or r.close) / div[r.trade_date] for r in rows)
    lo = min((r.low or r.close) / div[r.trade_date] for r in rows)
    return hi, lo


def price_series(session: Session, company_id: int, days: int) -> tuple[str | None, list[m.PriceDaily]]:
    P = m.PriceDaily
    exchanges = [
        e
        for (e,) in session.execute(
            select(P.exchange)
            .where(P.company_id == company_id)
            .group_by(P.exchange)
            .order_by(func.count().desc())
        )
    ]
    if not exchanges:
        return None, []
    exchange = "NSE" if "NSE" in exchanges else exchanges[0]
    last = session.execute(
        select(func.max(P.trade_date)).where(P.company_id == company_id, P.exchange == exchange)
    ).scalar()
    stmt = select(P).where(P.company_id == company_id, P.exchange == exchange)
    if days > 0 and last is not None:
        stmt = stmt.where(P.trade_date > last - timedelta(days=days))
    return exchange, list(session.execute(stmt.order_by(P.trade_date)).scalars())


def record_counts(session: Session, company_id: int) -> dict[str, int]:
    """Row counts per company for the tab badges."""
    pairs = {
        "documents": m.Document,
        "announcements": m.Announcement,
        "guidance": m.Guidance,
        "people": m.CompanyRole,
        "flags": m.Flag,
        "ratings": m.RatingAction,
        "regulatory": m.RegulatoryAction,
        "reports": m.Report,
        "financial_facts": m.FinancialFact,
        "expected_events": m.ExpectedEvent,
    }
    out = {}
    for key, model in pairs.items():
        out[key] = session.execute(
            select(func.count()).select_from(model).where(model.company_id == company_id)
        ).scalar_one()
    return out


def latest_report(session: Session, company_id: int) -> m.Report | None:
    R = m.Report
    return session.execute(
        select(R).where(R.company_id == company_id).order_by(R.as_of.desc(), R.id.desc()).limit(1)
    ).scalar_one_or_none()


# --------------------------------------------------------------------------- financials and metrics


def financial_combos(session: Session, company_id: int) -> list[tuple[str, str, str, int]]:
    F = m.FinancialFact
    stmt = (
        select(F.basis, F.statement, F.period_type, func.count(func.distinct(F.period_end)))
        .where(F.company_id == company_id)
        .group_by(F.basis, F.statement, F.period_type)
        .order_by(F.basis, F.statement, F.period_type)
    )
    return [(b, s, pt, n) for b, s, pt, n in session.execute(stmt)]


def financial_table(
    session: Session, company_id: int, basis: str, statement: str, period_type: str, limit: int
) -> tuple[list[date], list[tuple[str, str, list[float | None]]], str | None]:
    """Period x line-item table, newest ``limit`` periods, oldest first."""
    F = m.FinancialFact
    base = (
        F.company_id == company_id,
        F.basis == basis,
        F.statement == statement,
        F.period_type == period_type,
    )
    periods = [
        d
        for (d,) in session.execute(
            select(F.period_end)
            .where(*base)
            .group_by(F.period_end)
            .order_by(F.period_end.desc())
            .limit(limit)
        )
    ]
    periods.sort()
    if not periods:
        return [], [], None
    idx = {d: i for i, d in enumerate(periods)}
    facts = session.execute(
        select(F.line_item, F.dimension, F.period_end, F.value, F.unit, F.id)
        .where(*base, F.period_end.in_(periods))
        .order_by(F.id)
    ).all()
    order: dict[tuple[str, str], int] = {}
    table: dict[tuple[str, str], list[float | None]] = {}
    units: dict[str, int] = defaultdict(int)
    for line, dim, pe, value, unit, _ in facts:
        key = (line, dim or "")
        if key not in table:
            table[key] = [None] * len(periods)
            order[key] = len(order)
        table[key][idx[pe]] = float(value) if value is not None else None
        units[unit] += 1
    rows = [(k[0], k[1], table[k]) for k in sorted(table, key=lambda k: order[k])]
    unit = max(units, key=lambda u: units[u]) if units else None
    return periods, rows, unit


def metric_series(
    session: Session,
    company_id: int,
    names: Sequence[str] | None,
    basis: str | None,
    period_type: str | None,
) -> tuple[list[str], list[tuple[str, str, str, list[tuple[date, float | None, float | None]]]]]:
    V = m.MetricValue
    available = [
        n
        for (n,) in session.execute(
            select(V.metric).where(V.company_id == company_id).group_by(V.metric).order_by(V.metric)
        )
    ]
    stmt = select(V.metric, V.basis, V.period_type, V.period_end, V.value, V.peer_percentile).where(
        V.company_id == company_id
    )
    if names:
        stmt = stmt.where(V.metric.in_(list(names)))
    if basis:
        stmt = stmt.where(V.basis == basis)
    if period_type:
        stmt = stmt.where(V.period_type == period_type)
    series: dict[tuple[str, str, str], list[tuple[date, float | None, float | None]]] = defaultdict(list)
    for metric, b, pt, pe, value, pct in session.execute(
        stmt.order_by(V.metric, V.basis, V.period_type, V.period_end)
    ):
        series[(metric, b, pt)].append((pe, value, pct))
    return available, [(k[0], k[1], k[2], v) for k, v in series.items()]


# --------------------------------------------------------------------------- ownership


def ownership(session: Session, company_id: int) -> dict[str, list[Any]]:
    S, P, T, D = m.Shareholding, m.PledgeSnapshot, m.InsiderTrade, m.MarketDeal
    return {
        "shareholding": list(
            session.execute(
                select(S).where(S.company_id == company_id).order_by(S.period_end, S.category)
            ).scalars()
        ),
        "pledges": list(
            session.execute(select(P).where(P.company_id == company_id).order_by(P.as_of)).scalars()
        ),
        "insider_trades": list(
            session.execute(
                select(T)
                .where(T.company_id == company_id)
                .order_by(func.coalesce(T.disclosed_on, T.txn_date_to).desc().nulls_last(), T.id.desc())
                .limit(100)
            ).scalars()
        ),
        "deals": list(
            session.execute(
                select(D)
                .where(D.company_id == company_id)
                .order_by(D.deal_date.desc(), D.id.desc())
                .limit(100)
            ).scalars()
        ),
    }


# --------------------------------------------------------------------------- peers


def peer_group(session: Session, company: m.Company) -> tuple[str | None, str | None, list[int]]:
    """Companies in the same NSE basic industry; falls back to industry, then sector."""
    C = m.Company
    for field_name in ("industry_basic", "industry", "industry_sector"):
        value = getattr(company, field_name)
        if not value:
            continue
        ids = [cid for (cid,) in session.execute(select(C.id).where(getattr(C, field_name) == value))]
        if len(ids) > 1:
            return field_name, value, ids
    return None, None, [company.id]


# --------------------------------------------------------------------------- management, people


def doc_refs(session: Session, ids: Iterable[int | None]) -> dict[int, m.Document]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    return {d.id: d for d in session.execute(select(m.Document).where(m.Document.id.in_(wanted))).scalars()}


def guidance_rows(session: Session, company_id: int) -> list[m.Guidance]:
    G = m.Guidance
    return list(
        session.execute(
            select(G)
            .where(G.company_id == company_id)
            .order_by(G.made_on.desc().nulls_last(), G.due_period_end.desc().nulls_last(), G.id.desc())
        ).scalars()
    )


def extracted_facts(session: Session, company_id: int, module: str) -> list[m.ExtractedFact]:
    E = m.ExtractedFact
    return list(
        session.execute(
            select(E)
            .where(E.company_id == company_id, E.module == module)
            .order_by(E.period_end.desc().nulls_last(), E.key, E.id)
        ).scalars()
    )


def people(session: Session, company_id: int) -> list[tuple[m.CompanyRole, m.Person]]:
    R, P = m.CompanyRole, m.Person
    stmt = (
        select(R, P)
        .join(P, P.id == R.person_id)
        .where(R.company_id == company_id)
        .order_by(R.end_date.is_not(None), R.role, P.name, R.start_date.desc().nulls_last())
    )
    return [(r, p) for r, p in session.execute(stmt)]


def other_roles(
    session: Session, person_ids: Sequence[int], company_id: int
) -> dict[int, list[tuple[str, str, str, bool]]]:
    if not person_ids:
        return {}
    R, C = m.CompanyRole, m.Company
    stmt = (
        select(R.person_id, C.isin, C.name, R.role, R.end_date)
        .join(C, C.id == R.company_id)
        .where(R.person_id.in_(list(person_ids)), R.company_id != company_id)
        .order_by(C.name)
    )
    out: dict[int, list[tuple[str, str, str, bool]]] = defaultdict(list)
    for pid, isin, name, role, end in session.execute(stmt):
        out[pid].append((isin, name, role, end is None))
    return out


def person_regulatory(session: Session, person_ids: Sequence[int]) -> dict[int, list[m.RegulatoryAction]]:
    if not person_ids:
        return {}
    A = m.RegulatoryAction
    out: dict[int, list[m.RegulatoryAction]] = defaultdict(list)
    for a in session.execute(
        select(A).where(A.person_id.in_(list(person_ids))).order_by(A.order_date.desc().nulls_last())
    ).scalars():
        out[a.person_id].append(a)
    return out


# --------------------------------------------------------------------------- flags, ratings, regulatory


def company_flags(session: Session, company_id: int, status: str | None) -> list[m.Flag]:
    F = m.Flag
    stmt = select(F).where(F.company_id == company_id)
    if status:
        stmt = stmt.where(F.status == status)
    sev = case((F.severity == "exclude", 0), (F.severity == "warning", 1), else_=2)
    return list(session.execute(stmt.order_by((F.status != "open"), sev, F.last_seen.desc())).scalars())


def ratings(session: Session, company_id: int) -> list[m.RatingAction]:
    R = m.RatingAction
    return list(
        session.execute(
            select(R).where(R.company_id == company_id).order_by(R.action_date.desc(), R.agency, R.id.desc())
        ).scalars()
    )


def regulatory(
    session: Session, company_id: int
) -> tuple[list[m.RegulatoryAction], list[m.SurveillanceStatus]]:
    A, S = m.RegulatoryAction, m.SurveillanceStatus
    actions = list(
        session.execute(
            select(A)
            .where(A.company_id == company_id)
            .order_by(A.order_date.desc().nulls_last(), A.id.desc())
        ).scalars()
    )
    surv = list(
        session.execute(
            select(S).where(S.company_id == company_id).order_by(S.as_of.desc(), S.exchange, S.measure)
        ).scalars()
    )
    return actions, surv


def all_flags(
    session: Session,
    *,
    status: str | None,
    severity: Sequence[str],
    rule_id: str | None,
    q: str | None,
    watchlist: bool | None,
    page: int,
    page_size: int,
) -> tuple[list[tuple[m.Flag, m.Company]], int, dict[str, int], dict[str, int]]:
    F, C = m.Flag, m.Company
    conds: list[Any] = []
    if status:
        conds.append(F.status == status)
    if severity:
        conds.append(F.severity.in_(list(severity)))
    if rule_id:
        conds.append(F.rule_id == rule_id)
    if q:
        pat = f"%{_escape_like(q.strip())}%"
        conds.append(
            or_(
                C.name.ilike(pat, escape="\\"),
                C.isin.ilike(pat, escape="\\"),
                C.primary_symbol.ilike(pat, escape="\\"),
                F.title.ilike(pat, escape="\\"),
            )
        )
    if watchlist is not None:
        conds.append(C.is_watchlist.is_(watchlist))
    base = select(F, C).join(C, C.id == F.company_id).where(*conds)
    total = session.execute(select(func.count()).select_from(base.subquery())).scalar_one()
    sev = case((F.severity == "exclude", 0), (F.severity == "warning", 1), else_=2)
    rows = [
        (f, c)
        for f, c in session.execute(
            base.order_by(F.first_seen.desc(), sev, F.id.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
    ]
    # summaries ignore the severity / rule filters, so the user sees all choices
    sconds = [F.status == status] if status else []
    by_sev = dict(session.execute(select(F.severity, func.count()).where(*sconds).group_by(F.severity)).all())
    by_rule = dict(
        session.execute(
            select(F.rule_id, func.count()).where(*sconds).group_by(F.rule_id).order_by(func.count().desc())
        ).all()
    )
    return rows, total, by_sev, by_rule


def newest_open_flags(session: Session, limit: int) -> list[tuple[m.Flag, m.Company]]:
    rows, _, _, _ = all_flags(
        session, status="open", severity=[], rule_id=None, q=None, watchlist=None, page=1, page_size=limit
    )
    return rows


# --------------------------------------------------------------------------- documents, timeline


def documents(
    session: Session, company_id: int, doc_type: str | None, page: int, page_size: int
) -> tuple[list[m.Document], int, dict[str, int]]:
    D = m.Document
    conds = [D.company_id == company_id]
    if doc_type:
        conds.append(D.doc_type == doc_type)
    total = session.execute(select(func.count()).select_from(D).where(*conds)).scalar_one()
    rows = list(
        session.execute(
            select(D)
            .where(*conds)
            .order_by(D.published_at.desc().nulls_last(), D.period_end.desc().nulls_last(), D.id.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
        ).scalars()
    )
    types = dict(
        session.execute(
            select(D.doc_type, func.count()).where(D.company_id == company_id).group_by(D.doc_type)
        ).all()
    )
    return rows, total, types


def announcements_for(session: Session, company_id: int, limit: int) -> list[m.Announcement]:
    A = m.Announcement
    return list(
        session.execute(
            select(A).where(A.company_id == company_id).order_by(A.announced_at.desc()).limit(limit)
        ).scalars()
    )


def expected_events_for(session: Session, company_id: int, limit: int) -> list[m.ExpectedEvent]:
    E = m.ExpectedEvent
    eff = func.coalesce(E.scheduled_date, E.due_date, E.period_end)
    return list(
        session.execute(
            select(E).where(E.company_id == company_id).order_by(eff.desc()).limit(limit)
        ).scalars()
    )


# --------------------------------------------------------------------------- calendar, filings


def calendar_events(
    session: Session,
    *,
    date_from: date | None,
    date_to: date | None,
    statuses: Sequence[str],
    event_types: Sequence[str],
    watchlist: bool | None,
    company_id: int | None = None,
    limit: int = 1000,
) -> list[tuple[m.ExpectedEvent, m.Company]]:
    E, C = m.ExpectedEvent, m.Company
    eff = func.coalesce(E.scheduled_date, E.due_date)
    conds: list[Any] = []
    if date_from is not None:
        conds.append(eff >= date_from)
    if date_to is not None:
        conds.append(eff <= date_to)
    if statuses:
        conds.append(E.status.in_(list(statuses)))
    if event_types:
        conds.append(E.event_type.in_(list(event_types)))
    if watchlist is not None:
        conds.append(C.is_watchlist.is_(watchlist))
    if company_id is not None:
        conds.append(E.company_id == company_id)
    stmt = select(E, C).join(C, C.id == E.company_id).where(*conds).order_by(eff.asc().nulls_last(), C.name)
    return [(e, c) for e, c in session.execute(stmt.limit(limit))]


def filings(
    session: Session,
    *,
    types: Sequence[str],
    q: str | None,
    since: date | None,
    watchlist: bool | None,
    page: int,
    page_size: int,
) -> tuple[list[tuple[m.Announcement, m.Company | None, str | None]], int, dict[str, int]]:
    A, C, D = m.Announcement, m.Company, m.Document
    conds: list[Any] = []
    if types:
        named = [t for t in types if t != "unclassified"]
        parts = []
        if named:
            parts.append(A.classified_type.in_(named))
        if "unclassified" in types:
            parts.append(A.classified_type.is_(None))
        conds.append(or_(*parts))
    if q:
        pat = f"%{_escape_like(q.strip())}%"
        conds.append(
            or_(
                A.subject.ilike(pat, escape="\\"),
                A.category.ilike(pat, escape="\\"),
                A.symbol.ilike(pat, escape="\\"),
                C.name.ilike(pat, escape="\\"),
                C.isin.ilike(pat, escape="\\"),
            )
        )
    if since is not None:
        conds.append(A.announced_at >= datetime.combine(since, datetime.min.time(), tzinfo=UTC))
    if watchlist is not None:
        conds.append(C.is_watchlist.is_(watchlist))
    base = (
        select(A, C, D.parse_status)
        .outerjoin(C, C.id == A.company_id)
        .outerjoin(D, D.id == A.document_id)
        .where(*conds)
    )
    total = session.execute(select(func.count()).select_from(base.subquery())).scalar_one()
    rows = [
        (a, c, ps)
        for a, c, ps in session.execute(
            base.order_by(A.announced_at.desc(), A.id.desc()).limit(page_size).offset((page - 1) * page_size)
        )
    ]
    type_counts = {
        (k or "unclassified"): n
        for k, n in session.execute(select(A.classified_type, func.count()).group_by(A.classified_type))
    }
    return rows, total, type_counts


# --------------------------------------------------------------------------- reports


def reports(
    session: Session, *, kind: str | None, isin: str | None, q: str | None, page: int, page_size: int
) -> tuple[list[tuple[m.Report, m.Company | None]], int]:
    R, C = m.Report, m.Company
    conds: list[Any] = []
    if kind:
        conds.append(R.kind == kind)
    if isin:
        conds.append(C.isin == isin.upper())
    if q:
        pat = f"%{_escape_like(q.strip())}%"
        conds.append(
            or_(
                C.name.ilike(pat, escape="\\"),
                C.isin.ilike(pat, escape="\\"),
                R.summary.ilike(pat, escape="\\"),
            )
        )
    base = select(R, C).outerjoin(C, C.id == R.company_id).where(*conds)
    total = session.execute(select(func.count()).select_from(base.subquery())).scalar_one()
    rows = [
        (r, c)
        for r, c in session.execute(
            base.order_by(R.as_of.desc(), R.id.desc()).limit(page_size).offset((page - 1) * page_size)
        )
    ]
    return rows, total


def report_with_company(session: Session, report_id: int) -> tuple[m.Report, m.Company | None] | None:
    R, C = m.Report, m.Company
    row = session.execute(select(R, C).outerjoin(C, C.id == R.company_id).where(R.id == report_id)).first()
    return (row[0], row[1]) if row else None


# --------------------------------------------------------------------------- pipeline


def queue_table_present(session: Session) -> bool:
    return session.execute(text("SELECT to_regclass('public.procrastinate_jobs')")).scalar() is not None


def job_counts(session: Session) -> list[tuple[str, str, int]]:
    rows = session.execute(
        text(
            "SELECT queue_name, status::text AS status, count(*) AS n FROM procrastinate_jobs "
            "GROUP BY queue_name, status::text ORDER BY queue_name, status::text"
        )
    )
    return [(q, s, int(n)) for q, s, n in rows]


def recent_failed_jobs(session: Session, limit: int = 20) -> list[dict[str, Any]]:
    rows = session.execute(
        text(
            "SELECT id, task_name, queue_name, attempts, scheduled_at FROM procrastinate_jobs "
            "WHERE status::text = 'failed' ORDER BY id DESC LIMIT :n"
        ),
        {"n": limit},
    )
    return [
        {
            "id": r.id,
            "task_name": r.task_name,
            "queue": r.queue_name,
            "attempts": r.attempts,
            "scheduled_at": r.scheduled_at,
        }
        for r in rows
    ]


def source_health(session: Session) -> list[m.SourceHealth]:
    H = m.SourceHealth
    order = case((H.status == "down", 0), (H.status == "degraded", 1), (H.status == "unknown", 2), else_=3)
    return list(session.execute(select(H).order_by(order, H.source)).scalars())


def documents_by_status(session: Session) -> dict[str, int]:
    D = m.Document
    return dict(session.execute(select(D.parse_status, func.count()).group_by(D.parse_status)).all())


def table_counts(session: Session) -> dict[str, int]:
    models = {
        "company": m.Company,
        "document": m.Document,
        "announcement": m.Announcement,
        "financial_fact": m.FinancialFact,
        "metric_value": m.MetricValue,
        "price_daily": m.PriceDaily,
        "extracted_fact": m.ExtractedFact,
        "guidance": m.Guidance,
        "flag": m.Flag,
        "score": m.Score,
        "report": m.Report,
    }
    return {k: session.execute(select(func.count()).select_from(v)).scalar_one() for k, v in models.items()}


# --------------------------------------------------------------------------- home, meta


def home_stats(session: Session) -> dict[str, Any]:
    C, F, R = m.Company, m.Flag, m.Report
    companies, pilot, watch = session.execute(
        select(func.count(), func.count().filter(C.in_pilot), func.count().filter(C.is_watchlist))
    ).one()
    reports_n = session.execute(select(func.count()).select_from(R)).scalar_one()
    sev = dict(
        session.execute(select(F.severity, func.count()).where(F.status == "open").group_by(F.severity)).all()
    )
    return {
        "companies": companies,
        "pilot": pilot,
        "watchlist": watch,
        "reports": reports_n,
        "open_flags": sev,
    }


def shortlist_settings() -> dict[str, Any]:
    try:
        return dict(load_yaml("scoring").get("shortlist") or {})
    except FileNotFoundError:
        return {}


def industry_options(session: Session) -> list[tuple[str, str, int]]:
    C = m.Company
    out: list[tuple[str, str, int]] = []
    for level in ("industry_macro", "industry_sector", "industry", "industry_basic"):
        col = getattr(C, level)
        for value, n in session.execute(
            select(col, func.count()).where(col.is_not(None), col != "").group_by(col).order_by(col)
        ):
            out.append((level, value, n))
    return out


def distinct_values(session: Session, col) -> list[str]:
    return [v for (v,) in session.execute(select(col).where(col.is_not(None)).group_by(col).order_by(col))]


def watchlist_companies(session: Session) -> list[m.Company]:
    C = m.Company
    return list(session.execute(select(C).where(C.is_watchlist.is_(True)).order_by(C.name)).scalars())


def set_watchlist(session: Session, company: m.Company, value: bool | None) -> bool:
    """Set (or toggle when ``value`` is None) ``company.is_watchlist``. The caller commits."""
    company.is_watchlist = (not company.is_watchlist) if value is None else bool(value)
    session.flush()
    return company.is_watchlist
