"""Shared data contracts (Pydantic) between modules.

Collectors and extractors RETURN these records. They do not write to the database
themselves; ``stockintel.core.repository`` persists records. This keeps each module
testable without a database.

Shared file: only the integrator edits this file. Ask for a change in your report.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------- enums


class Exchange(StrEnum):
    NSE = "NSE"
    BSE = "BSE"


class DocType(StrEnum):
    ANNUAL_REPORT = "annual_report"
    RESULTS = "results"  # quarterly / annual financial results PDF
    RESULTS_XBRL = "results_xbrl"
    SHAREHOLDING_XBRL = "shareholding_xbrl"
    GOVERNANCE_XBRL = "governance_xbrl"
    TRANSCRIPT = "transcript"  # earnings-call transcript
    CONCALL_AUDIO = "concall_audio"
    PRESENTATION = "presentation"  # investor presentation
    RATING_RATIONALE = "rating_rationale"
    REG30_EVENT = "reg30_event"  # other material events (orders, M&A, KMP change, ...)
    BOARD_MEETING = "board_meeting"
    AGM_NOTICE = "agm_notice"
    RPT_DISCLOSURE = "rpt_disclosure"
    OFFER_DOCUMENT = "offer_document"  # DRHP / RHP / prospectus
    REGULATORY_ORDER = "regulatory_order"
    BROKER_REPORT = "broker_report"
    INDUSTRY_REPORT = "industry_report"
    OTHER = "other"


class ParseStatus(StrEnum):
    PENDING = "pending"
    PARSED = "parsed"
    OCR_NEEDED = "ocr_needed"
    FAILED = "failed"
    SKIPPED = "skipped"


class PeriodType(StrEnum):
    QUARTER = "Q"
    HALF = "H"
    NINE_MONTHS = "9M"
    YEAR = "FY"
    INSTANT = "I"  # balance-sheet date
    TTM = "TTM"
    DAILY = "D"


class Basis(StrEnum):
    STANDALONE = "standalone"
    CONSOLIDATED = "consolidated"


class Statement(StrEnum):
    PL = "pl"
    BS = "bs"
    CF = "cf"
    SEGMENT = "segment"
    OTHER = "other"


class AccountingTemplate(StrEnum):
    CORPORATE = "corporate"
    BANK = "bank"
    NBFC = "nbfc"
    INSURANCE = "insurance"


class Tier(StrEnum):
    A = "A"  # structured data only
    B = "B"  # + light LLM on small documents
    C = "C"  # deep tier: full document analysis + report


class EventType(StrEnum):
    RESULTS = "results"
    BOARD_MEETING = "board_meeting"
    SHAREHOLDING = "shareholding"
    GOVERNANCE = "governance"
    TRANSCRIPT = "transcript"
    ANNUAL_REPORT = "annual_report"
    AGM = "agm"


class EventStatus(StrEnum):
    EXPECTED = "expected"
    ANNOUNCED = "announced"
    RECEIVED = "received"
    PROCESSED = "processed"
    OVERDUE = "overdue"


class Severity(StrEnum):
    EXCLUDE = "exclude"
    WARNING = "warning"
    INFO = "info"


class GuidanceStatus(StrEnum):
    PENDING = "pending"
    MET = "met"
    PARTLY_MET = "partly_met"
    MISSED = "missed"
    DROPPED = "dropped"
    UNVERIFIABLE = "unverifiable"


class MatchStatus(StrEnum):
    CONFIRMED = "confirmed"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"


class SourceStatus(StrEnum):
    UP = "up"
    DEGRADED = "degraded"
    DOWN = "down"
    UNKNOWN = "unknown"


class _Rec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=False, use_enum_values=True)


# --------------------------------------------------------------------------- universe


class ListingRecord(_Rec):
    exchange: str
    symbol: str  # NSE symbol or BSE scrip code
    series_or_group: str | None = None
    status: str = "active"
    listed_on: date | None = None


class CompanyRecord(_Rec):
    isin: str = Field(min_length=12, max_length=12)
    name: str
    cin: str | None = None
    country: str = "IN"
    listings: list[ListingRecord] = Field(default_factory=list)
    industry_macro: str | None = None
    industry_sector: str | None = None
    industry: str | None = None
    industry_basic: str | None = None
    size_category: str | None = None
    accounting_template: AccountingTemplate = AccountingTemplate.CORPORATE
    face_value: Decimal | None = None
    shares_outstanding: int | None = None
    status: str = "active"
    meta: dict[str, Any] = Field(default_factory=dict)


class PersonRecord(_Rec):
    name: str
    din: str | None = None
    profile: dict[str, Any] = Field(default_factory=dict)  # qualifications, experience, age, ...


class CompanyRoleRecord(_Rec):
    isin: str
    person: PersonRecord
    role: str  # director | independent_director | md | ceo | cfo | cs | chairman | promoter | auditor
    category: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    end_reason: str | None = None
    source_url: str | None = None


# --------------------------------------------------------------------------- market data


class PriceBar(_Rec):
    exchange: str
    symbol: str
    isin: str | None = None
    trade_date: date
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    prev_close: float | None = None
    volume: int | None = None
    traded_value: float | None = None
    trades: int | None = None
    delivery_qty: int | None = None


class AnnouncementRecord(_Rec):
    exchange: str
    exchange_ref: str  # stable id from the exchange
    symbol: str | None = None
    isin: str | None = None
    company_name: str | None = None
    category: str | None = None
    subcategory: str | None = None
    subject: str | None = None
    body: str | None = None
    announced_at: datetime
    attachment_url: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)


class EventCalendarRecord(_Rec):
    """A scheduled corporate event (board meeting, concall, AGM) from an exchange calendar."""

    exchange: str
    symbol: str | None = None
    isin: str | None = None
    event_type: str  # EventType value
    event_date: date
    purpose: str | None = None
    period_end: date | None = None
    raw: dict[str, Any] = Field(default_factory=dict)


class FilingRef(_Rec):
    """A downloadable document found at a source (not yet downloaded)."""

    url: str
    doc_type: str  # DocType value
    source: str  # nse | bse | sebi | crisil | ...
    isin: str | None = None
    symbol: str | None = None
    title: str | None = None
    published_at: datetime | None = None
    period_end: date | None = None
    period_type: str | None = None
    basis: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class FinancialFactRecord(_Rec):
    isin: str
    period_start: date | None = None
    period_end: date
    period_type: str  # PeriodType value
    basis: str  # Basis value
    statement: str  # Statement value
    line_item: str  # normalized key, see stockintel.xbrl taxonomy
    dimension: str = ""  # segment name, or "" for the whole company
    value: Decimal | None
    unit: str = "INR"
    source_concept: str | None = None
    source_url: str | None = None
    is_audited: bool | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class ShareholdingRecord(_Rec):
    isin: str
    period_end: date
    # promoter | public | fii | dii | mutual_funds | insurance | government | non_institutions | other | total
    category: str
    pct: float | None = None
    shares: int | None = None
    holders: int | None = None
    pledged_pct: float | None = None
    source_url: str | None = None


class PledgeRecord(_Rec):
    isin: str
    as_of: date
    promoter_holding_pct: float | None = None
    pledged_pct_of_promoter: float | None = None
    pledged_pct_of_total: float | None = None
    source: str | None = None


class InsiderTradeRecord(_Rec):
    isin: str
    person_name: str | None = None
    person_category: str | None = None
    txn_type: str
    security_type: str | None = None
    shares: int | None = None
    value: Decimal | None = None
    txn_date_from: date | None = None
    txn_date_to: date | None = None
    disclosed_on: date | None = None
    mode: str | None = None
    exchange: str | None = None
    source_ref: str


class MarketDealRecord(_Rec):
    isin: str | None = None
    symbol: str | None = None
    deal_date: date
    exchange: str
    deal_type: str  # bulk | block
    client_name: str | None = None
    side: str | None = None
    quantity: int | None = None
    price: float | None = None
    source_ref: str


# --------------------------------------------------------------------------- risk data


class RatingActionRecord(_Rec):
    isin: str | None = None
    company_name: str
    agency: str
    instrument: str | None = None
    amount_cr: Decimal | None = None
    rating: str | None = None
    outlook: str | None = None
    watch: str | None = None
    action: str  # assigned | upgraded | downgraded | reaffirmed | withdrawn | suspended | other
    action_date: date
    issuer_not_cooperating: bool = False
    rationale_url: str | None = None
    source_ref: str


class SurveillanceRecord(_Rec):
    exchange: str
    symbol: str | None = None
    isin: str | None = None
    measure: str  # ASM_LT | ASM_ST | GSM | ESM | IBC | T2T | Z | SUSPENDED
    stage: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    as_of: date


class RegulatoryActionRecord(_Rec):
    regulator: str  # SEBI | NSE | BSE | RBI | MCA | IBBI
    action_type: str  # order | penalty | debarment | settlement | fine | insolvency | recovery | other
    title: str
    order_date: date | None = None
    amount: Decimal | None = None
    url: str | None = None
    entities: list[str] = Field(default_factory=list)  # names in the order
    isin: str | None = None  # the source states it, or the entity matcher found it
    match_confidence: float | None = None
    match_status: str | None = None  # MatchStatus value
    source_ref: str


class NewsRecord(_Rec):
    isin: str | None = None
    title: str
    url: str
    source: str | None = None
    published_at: datetime | None = None
    summary: str | None = None


class IndustryStatRecord(_Rec):
    industry_key: str
    metric: str
    period_end: date
    value: float | None
    unit: str | None = None
    source: str
    url: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class ThirdPartyReportRecord(_Rec):
    isin: str | None = None
    industry_key: str | None = None
    publisher: str | None = None
    report_type: str  # broker | industry | consulting
    title: str
    url: str
    published_on: date | None = None
    rating: str | None = None
    target_price: Decimal | None = None
    summary: str | None = None


# --------------------------------------------------------------------------- documents


class ParsedPage(_Rec):
    number: int  # 1-based page number
    text: str
    is_scanned: bool = False


class ParsedDocument(_Rec):
    pages: list[ParsedPage]
    parser: str
    meta: dict[str, Any] = Field(default_factory=dict)

    @property
    def full_text(self) -> str:
        return "\n\n".join(p.text for p in self.pages)


class SectionRecord(_Rec):
    section_type: str  # mdna | directors_report | corporate_governance | brsr | auditor_report | ...
    title: str | None = None
    page_from: int
    page_to: int
    confidence: float | None = None
    basis: str | None = None  # standalone | consolidated, for statement/auditor sections
    meta: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- LLM output


class Evidence(_Rec):
    quote: str  # verbatim text from the document
    page: int | None = None


class ExtractedFactRecord(_Rec):
    module: str  # business_profile | supply_chain | customers | order_book | audit | ...
    key: str
    value: dict[str, Any]
    period_end: date | None = None
    evidence: Evidence
    confidence: float | None = None
    validated: bool = False
    validation_note: str | None = None
    model: str
    prompt_version: str


class GuidanceRecord(_Rec):
    made_on: date | None = None
    speaker: str | None = None
    metric: str  # revenue_growth | ebitda_margin | capex | capacity | plant_commissioning | ...
    target_text: str
    target_low: float | None = None
    target_high: float | None = None
    unit: str | None = None
    due_period_end: date | None = None
    evidence: Evidence
    model: str
    prompt_version: str


# --------------------------------------------------------------------------- results


class FlagRecord(_Rec):
    isin: str
    rule_id: str
    severity: str  # Severity value
    title: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class ScoreRecord(_Rec):
    isin: str
    as_of: date
    pillar: str
    value: float | None
    components: dict[str, Any] = Field(default_factory=dict)


class MetricRecord(_Rec):
    isin: str
    period_end: date
    period_type: str
    basis: str
    metric: str
    value: float | None
    peer_percentile: float | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
