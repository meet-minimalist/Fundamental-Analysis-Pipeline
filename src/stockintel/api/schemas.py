"""Pydantic response models of the website API.

All money values are plain numbers in the unit that the database stores (INR for
``financial_fact``; crore for ``rating_action.amount_cr``). The frontend formats them.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page(BaseModel, Generic[T]):  # noqa: UP046 - pydantic generic model
    items: list[T]
    total: int
    page: int
    page_size: int


# --------------------------------------------------------------------------- companies


class CompanyBrief(ORM):
    isin: str
    name: str
    primary_symbol: str | None = None
    primary_exchange: str | None = None
    industry_sector: str | None = None
    industry: str | None = None
    industry_basic: str | None = None
    size_category: str | None = None
    tier: str = "A"
    is_watchlist: bool = False
    in_pilot: bool = False


class ListingOut(ORM):
    exchange: str
    symbol: str
    series_or_group: str | None = None
    status: str
    listed_on: date | None = None


class CompanyDetail(CompanyBrief):
    cin: str | None = None
    country: str = "IN"
    status: str = "active"
    industry_macro: str | None = None
    accounting_template: str = "corporate"
    face_value: float | None = None
    shares_outstanding: int | None = None
    fy_end_month: int = 3
    listings: list[ListingOut] = Field(default_factory=list)


class FlagCounts(BaseModel):
    exclude: int = 0
    warning: int = 0
    info: int = 0
    total: int = 0


class PriceInfo(BaseModel):
    exchange: str
    trade_date: date
    close: float | None = None
    prev_close: float | None = None
    change_pct: float | None = None


class ScreenRow(CompanyBrief):
    total_score: float | None = None
    score_as_of: date | None = None
    scores: dict[str, float | None] = Field(default_factory=dict)
    price: float | None = None
    price_date: date | None = None
    change_pct: float | None = None
    market_cap: float | None = None  # INR
    flags: FlagCounts = Field(default_factory=FlagCounts)
    metrics: dict[str, float | None] = Field(default_factory=dict)
    is_self: bool = False


class ScreenResult(Page[ScreenRow]):
    sort: str
    order: str


class WatchlistIn(BaseModel):
    watchlist: bool | None = None  # None = toggle


class WatchlistOut(BaseModel):
    isin: str
    is_watchlist: bool


# --------------------------------------------------------------------------- scores and metrics


class PillarScore(BaseModel):
    pillar: str
    value: float | None = None
    as_of: date
    weight: float | None = None
    components: dict[str, Any] = Field(default_factory=dict)


class MetricPoint(BaseModel):
    metric: str
    value: float | None = None
    period_end: date
    period_type: str
    basis: str
    peer_percentile: float | None = None


class SeriesPoint(BaseModel):
    period_end: date
    value: float | None = None
    peer_percentile: float | None = None


class MetricSeries(BaseModel):
    metric: str
    basis: str
    period_type: str
    points: list[SeriesPoint]


class MetricSeriesResult(BaseModel):
    available: list[str]
    series: list[MetricSeries]


class ReportOut(BaseModel):
    id: int
    kind: str
    as_of: date
    score_total: float | None = None
    summary: str | None = None
    has_md: bool = False
    has_pdf: bool = False
    created_at: datetime | None = None
    company: CompanyBrief | None = None


class ReportDetail(ReportOut):
    markdown: str | None = None
    html: str | None = None


class CompanyOverview(BaseModel):
    company: CompanyDetail
    price: PriceInfo | None = None
    high_52w: float | None = None
    low_52w: float | None = None
    market_cap: float | None = None
    total_score: float | None = None
    score_as_of: date | None = None
    pillars: list[PillarScore]
    flags: FlagCounts
    key_metrics: list[MetricPoint]
    latest_report: ReportOut | None = None
    counts: dict[str, int]


class PricePoint(BaseModel):
    trade_date: date
    close: float | None = None
    volume: int | None = None


class PriceSeries(BaseModel):
    exchange: str | None = None
    points: list[PricePoint]


# --------------------------------------------------------------------------- financials


class FinancialCombo(BaseModel):
    basis: str
    statement: str
    period_type: str
    periods: int


class FinancialRow(BaseModel):
    line_item: str
    dimension: str = ""
    values: list[float | None]


class FinancialTable(BaseModel):
    basis: str | None = None
    statement: str | None = None
    period_type: str | None = None
    unit: str | None = None
    periods: list[date]
    rows: list[FinancialRow]
    available: list[FinancialCombo]


# --------------------------------------------------------------------------- ownership


class ShareholdingPoint(ORM):
    period_end: date
    category: str
    pct: float | None = None
    pledged_pct: float | None = None
    holders: int | None = None


class PledgePoint(ORM):
    as_of: date
    promoter_holding_pct: float | None = None
    pledged_pct_of_promoter: float | None = None
    pledged_pct_of_total: float | None = None
    source: str | None = None


class InsiderTradeOut(ORM):
    id: int
    person_name: str | None = None
    person_category: str | None = None
    txn_type: str
    security_type: str | None = None
    shares: int | None = None
    value: float | None = None
    txn_date_from: date | None = None
    txn_date_to: date | None = None
    disclosed_on: date | None = None
    mode: str | None = None
    exchange: str | None = None


class MarketDealOut(ORM):
    id: int
    deal_date: date
    exchange: str
    deal_type: str
    client_name: str | None = None
    side: str | None = None
    quantity: int | None = None
    price: float | None = None


class OwnershipOut(BaseModel):
    shareholding: list[ShareholdingPoint]
    pledges: list[PledgePoint]
    insider_trades: list[InsiderTradeOut]
    deals: list[MarketDealOut]


# --------------------------------------------------------------------------- peers


class PeersOut(BaseModel):
    group_field: str | None = None  # industry_basic | industry | None
    group_value: str | None = None
    metrics: list[str]
    items: list[ScreenRow]


# --------------------------------------------------------------------------- documents


class DocRef(ORM):
    id: int
    title: str | None = None
    doc_type: str
    source_url: str | None = None
    published_at: datetime | None = None


class DocumentOut(ORM):
    id: int
    doc_type: str
    source: str
    source_url: str | None = None
    title: str | None = None
    published_at: datetime | None = None
    period_end: date | None = None
    period_type: str | None = None
    mime: str | None = None
    size_bytes: int | None = None
    pages: int | None = None
    parse_status: str
    parser: str | None = None
    is_scanned: bool | None = None


class DocumentPage(Page[DocumentOut]):
    doc_types: dict[str, int]


# --------------------------------------------------------------------------- management and people


class GuidanceOut(ORM):
    id: int
    made_on: date | None = None
    speaker: str | None = None
    metric: str
    target_text: str
    target_low: float | None = None
    target_high: float | None = None
    unit: str | None = None
    due_period_end: date | None = None
    quote: str
    page: int | None = None
    status: str
    resolved_on: date | None = None
    resolution: dict[str, Any] = Field(default_factory=dict)
    model: str | None = None
    document: DocRef | None = None
    resolution_document: DocRef | None = None


class ExtractedFactOut(ORM):
    id: int
    module: str
    key: str
    value: dict[str, Any] = Field(default_factory=dict)
    period_end: date | None = None
    quote: str | None = None
    page: int | None = None
    confidence: float | None = None
    validated: bool = False
    validation_note: str | None = None
    model: str
    prompt_version: str
    document: DocRef | None = None


class ManagementOut(BaseModel):
    guidance: list[GuidanceOut]
    status_counts: dict[str, int]
    hit_rate: float | None = None
    tone: list[ExtractedFactOut]


class RegulatoryActionOut(ORM):
    id: int
    regulator: str
    action_type: str
    title: str
    order_date: date | None = None
    amount: float | None = None
    url: str | None = None
    entities: list[Any] = Field(default_factory=list)
    match_confidence: float | None = None
    match_status: str


class OtherRole(BaseModel):
    isin: str
    name: str
    role: str
    current: bool


class PersonRoleOut(BaseModel):
    role_id: int
    person_id: int
    name: str
    din: str | None = None
    role: str
    category: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    end_reason: str | None = None
    current: bool
    profile: dict[str, Any] = Field(default_factory=dict)
    other_roles: list[OtherRole] = Field(default_factory=list)
    regulatory_actions: list[RegulatoryActionOut] = Field(default_factory=list)


# --------------------------------------------------------------------------- flags, ratings, regulatory


class FlagOut(ORM):
    id: int
    rule_id: str
    severity: str
    title: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    first_seen: datetime
    last_seen: datetime
    status: str
    company: CompanyBrief | None = None


class FlagList(Page[FlagOut]):
    by_severity: dict[str, int]
    by_rule: dict[str, int]


class RatingOut(ORM):
    id: int
    agency: str
    instrument: str | None = None
    amount_cr: float | None = None
    rating: str | None = None
    outlook: str | None = None
    watch: str | None = None
    action: str
    action_date: date
    issuer_not_cooperating: bool = False
    rationale_url: str | None = None


class SurveillanceOut(ORM):
    id: int
    exchange: str
    measure: str
    stage: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    as_of: date


class RegulatoryOut(BaseModel):
    actions: list[RegulatoryActionOut]
    surveillance: list[SurveillanceOut]


# --------------------------------------------------------------------------- timeline, calendar, filings


class TimelineItem(BaseModel):
    kind: str  # announcement | expected_event
    at: datetime
    title: str
    type: str | None = None
    status: str | None = None
    url: str | None = None
    document_id: int | None = None


class CalendarItem(BaseModel):
    id: int
    company: CompanyBrief
    event_type: str
    period_end: date
    due_date: date | None = None
    scheduled_date: date | None = None
    received_at: datetime | None = None
    status: str
    notes: str | None = None
    effective_date: date | None = None  # scheduled date, else due date
    document_id: int | None = None


class FilingOut(BaseModel):
    id: int
    company: CompanyBrief | None = None
    exchange: str
    symbol: str | None = None
    category: str | None = None
    subcategory: str | None = None
    subject: str | None = None
    announced_at: datetime
    attachment_url: str | None = None
    classified_type: str | None = None
    document_id: int | None = None
    parse_status: str | None = None
    processed: bool = False


class FilingList(Page[FilingOut]):
    types: dict[str, int]


# --------------------------------------------------------------------------- home, pipeline, settings, meta


class HomeStats(BaseModel):
    companies: int
    pilot: int
    watchlist: int
    reports: int
    open_flags: FlagCounts


class HomeOut(BaseModel):
    alerts: list[FlagOut]
    top_ideas: list[ScreenRow]
    due_this_week: list[CalendarItem]
    overdue: list[CalendarItem]
    stats: HomeStats
    min_total_score: float | None = None


class SourceHealthOut(ORM):
    source: str
    status: str
    last_success: datetime | None = None
    last_failure: datetime | None = None
    last_error: str | None = None
    consecutive_failures: int = 0
    updated_at: datetime | None = None


class JobCount(BaseModel):
    queue: str
    status: str
    count: int


class FailedJob(BaseModel):
    id: int
    task_name: str
    queue: str
    attempts: int | None = None
    scheduled_at: datetime | None = None


class DiskInfo(BaseModel):
    data_root: str
    free_gb: float | None = None
    min_free_gb: float
    ok: bool | None = None


class PipelineOut(BaseModel):
    sources: list[SourceHealthOut]
    queue_table_present: bool
    jobs: list[JobCount]
    recent_failed: list[FailedJob]
    llm_backlog: int
    disk: DiskInfo
    documents_by_status: dict[str, int]
    table_counts: dict[str, int]


class ComponentWeight(BaseModel):
    name: str
    direction: str | None = None
    weight: float | None = None


class PillarWeight(BaseModel):
    name: str
    weight: float | None = None
    components: list[ComponentWeight]


class RedFlagRule(BaseModel):
    id: str
    severity: str
    title: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class SettingsOut(BaseModel):
    pillars: list[PillarWeight]
    min_peers: int | None = None
    shortlist: dict[str, Any] = Field(default_factory=dict)
    redflag_rules: list[RedFlagRule]
    universe: dict[str, Any]
    storage: dict[str, Any]
    watchlist: list[CompanyBrief]


class IndustryOption(BaseModel):
    level: str  # industry_sector | industry | industry_basic | industry_macro
    value: str
    count: int


class MetaOut(BaseModel):
    industries: list[IndustryOption]
    size_categories: list[str]
    tiers: list[str]
    pillars: list[str]
    metrics: list[str]
    severities: list[str]
    doc_types: list[str]
    event_types: list[str]
    event_statuses: list[str]
    classified_types: list[str]


class HealthOut(BaseModel):
    status: str
    database: str
    time: datetime
    version: str
