"""Database schema (SQLAlchemy 2 ORM). PostgreSQL 16 + pgvector.

Conventions
* Enumerations are stored as short strings; allowed values live in ``stockintel.core.contracts``.
* ``source_ref`` columns hold a stable id from the source, so collectors can upsert safely.
* Every table that collectors fill has a unique key, so every job is idempotent.
* Shared file: only the integrator edits this file. Ask for a change in your report.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from stockintel.core.config import load_yaml

EMBED_DIM: int = int(load_yaml("llm")["embedding"]["dimension"])

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map = {
        dict[str, Any]: JSONB,
        list[Any]: JSONB,
        datetime: DateTime(timezone=True),
        Decimal: Numeric(24, 4),
    }


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


def _fk(table: str, ondelete: str = "CASCADE") -> ForeignKey:
    return ForeignKey(f"{table}.id", ondelete=ondelete)


# --------------------------------------------------------------------------- universe


class Company(Timestamps, Base):
    __tablename__ = "company"

    id: Mapped[int] = mapped_column(primary_key=True)
    isin: Mapped[str] = mapped_column(String(12), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    cin: Mapped[str | None] = mapped_column(String(21))
    country: Mapped[str] = mapped_column(String(2), server_default="IN")
    primary_exchange: Mapped[str | None] = mapped_column(String(8))
    primary_symbol: Mapped[str | None] = mapped_column(String(32), index=True)
    industry_macro: Mapped[str | None] = mapped_column(String(128))
    industry_sector: Mapped[str | None] = mapped_column(String(128))
    industry: Mapped[str | None] = mapped_column(String(128))
    industry_basic: Mapped[str | None] = mapped_column(String(128), index=True)
    size_category: Mapped[str | None] = mapped_column(String(16))  # large | mid | small | micro
    accounting_template: Mapped[str] = mapped_column(String(16), server_default="corporate")
    tier: Mapped[str] = mapped_column(String(1), server_default="A")  # A | B | C
    is_watchlist: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    in_pilot: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    face_value: Mapped[Decimal | None]
    shares_outstanding: Mapped[int | None] = mapped_column(BigInteger)
    fy_end_month: Mapped[int] = mapped_column(Integer, server_default="3")
    meta: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))

    listings: Mapped[list[Listing]] = relationship(back_populates="company", cascade="all, delete-orphan")


class Listing(Timestamps, Base):
    __tablename__ = "listing"
    __table_args__ = (UniqueConstraint("exchange", "symbol"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    exchange: Mapped[str] = mapped_column(String(8))  # NSE | BSE | NYSE | NASDAQ
    symbol: Mapped[str] = mapped_column(String(32))  # NSE symbol or BSE scrip code
    series_or_group: Mapped[str | None] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    listed_on: Mapped[date | None] = mapped_column(Date)
    delisted_on: Mapped[date | None] = mapped_column(Date)

    company: Mapped[Company] = relationship(back_populates="listings")


class Person(Timestamps, Base):
    __tablename__ = "person"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    normalized_name: Mapped[str] = mapped_column(String(255), index=True)
    din: Mapped[str | None] = mapped_column(String(8), unique=True)
    profile: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class CompanyRole(Timestamps, Base):
    __tablename__ = "company_role"
    __table_args__ = (UniqueConstraint("company_id", "person_id", "role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    person_id: Mapped[int] = mapped_column(_fk("person"), index=True)
    role: Mapped[str] = mapped_column(String(48))
    category: Mapped[str | None] = mapped_column(String(48))
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    end_reason: Mapped[str | None] = mapped_column(Text)
    source_document_id: Mapped[int | None] = mapped_column(_fk("document", "SET NULL"))
    meta: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


# --------------------------------------------------------------------------- documents


class Document(Timestamps, Base):
    __tablename__ = "document"
    __table_args__ = (Index("ix_document_company_type_period", "company_id", "doc_type", "period_end"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(_fk("company", "SET NULL"))
    doc_type: Mapped[str] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(32))
    source_url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None]
    period_end: Mapped[date | None] = mapped_column(Date)
    period_type: Mapped[str | None] = mapped_column(String(4))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    mime: Mapped[str | None] = mapped_column(String(96))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    pages: Mapped[int | None] = mapped_column(Integer)
    raw_path: Mapped[str | None] = mapped_column(Text)
    text_path: Mapped[str | None] = mapped_column(Text)
    parse_status: Mapped[str] = mapped_column(String(16), server_default="pending")
    parser: Mapped[str | None] = mapped_column(String(32))
    is_scanned: Mapped[bool | None] = mapped_column(Boolean)
    meta: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class DocumentSection(Base):
    __tablename__ = "document_section"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(_fk("document"), index=True)
    section_type: Mapped[str] = mapped_column(String(48))
    title: Mapped[str | None] = mapped_column(Text)
    page_from: Mapped[int] = mapped_column(Integer)
    page_to: Mapped[int] = mapped_column(Integer)
    confidence: Mapped[float | None] = mapped_column(Float)
    meta: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class Chunk(Base):
    __tablename__ = "chunk"
    __table_args__ = (
        Index(
            "ix_chunk_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(_fk("document"), index=True)
    section_id: Mapped[int | None] = mapped_column(_fk("document_section", "SET NULL"))
    seq: Mapped[int] = mapped_column(Integer)
    page_from: Mapped[int] = mapped_column(Integer)
    page_to: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int | None] = mapped_column(Integer)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBED_DIM))
    embedding_model: Mapped[str | None] = mapped_column(String(64))


class Announcement(Timestamps, Base):
    __tablename__ = "announcement"
    __table_args__ = (
        UniqueConstraint("exchange", "exchange_ref"),
        Index("ix_announcement_company_time", "company_id", "announced_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(_fk("company", "SET NULL"))
    exchange: Mapped[str] = mapped_column(String(8))
    exchange_ref: Mapped[str] = mapped_column(String(160))
    symbol: Mapped[str | None] = mapped_column(String(32))
    isin: Mapped[str | None] = mapped_column(String(12))
    category: Mapped[str | None] = mapped_column(String(160))
    subcategory: Mapped[str | None] = mapped_column(String(160))
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    announced_at: Mapped[datetime]
    attachment_url: Mapped[str | None] = mapped_column(Text)
    classified_type: Mapped[str | None] = mapped_column(String(32))  # a DocType value
    classified_confidence: Mapped[float | None] = mapped_column(Float)
    classified_tags: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    document_id: Mapped[int | None] = mapped_column(_fk("document", "SET NULL"))
    processed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    raw: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class ExpectedEvent(Timestamps, Base):
    __tablename__ = "expected_event"
    __table_args__ = (UniqueConstraint("company_id", "event_type", "period_end"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    event_type: Mapped[str] = mapped_column(String(32))
    period_end: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date, index=True)
    scheduled_date: Mapped[date | None] = mapped_column(Date)
    received_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(16), server_default="expected")
    document_id: Mapped[int | None] = mapped_column(_fk("document", "SET NULL"))
    notes: Mapped[str | None] = mapped_column(Text)


# --------------------------------------------------------------------------- numbers


class FinancialFact(Timestamps, Base):
    __tablename__ = "financial_fact"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "period_end", "period_type", "basis", "statement", "line_item", "dimension"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    period_type: Mapped[str] = mapped_column(String(4))  # Q | H | 9M | FY | I (instant)
    basis: Mapped[str] = mapped_column(String(16))  # standalone | consolidated
    statement: Mapped[str] = mapped_column(String(16))  # pl | bs | cf | segment | other
    line_item: Mapped[str] = mapped_column(String(96))
    dimension: Mapped[str] = mapped_column(String(160), server_default="")  # segment name or ""
    value: Mapped[Decimal | None]
    unit: Mapped[str] = mapped_column(String(16), server_default="INR")
    source_concept: Mapped[str | None] = mapped_column(String(255))
    source_document_id: Mapped[int | None] = mapped_column(_fk("document", "SET NULL"))
    is_audited: Mapped[bool | None] = mapped_column(Boolean)
    restated: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    meta: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class MetricValue(Timestamps, Base):
    __tablename__ = "metric_value"
    __table_args__ = (UniqueConstraint("company_id", "period_end", "period_type", "basis", "metric"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    period_end: Mapped[date] = mapped_column(Date)
    period_type: Mapped[str] = mapped_column(String(4))  # Q | TTM | FY | D (daily valuation)
    basis: Mapped[str] = mapped_column(String(16))
    metric: Mapped[str] = mapped_column(String(64), index=True)
    value: Mapped[float | None] = mapped_column(Float)
    peer_percentile: Mapped[float | None] = mapped_column(Float)
    meta: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class PriceDaily(Base):
    __tablename__ = "price_daily"

    company_id: Mapped[int] = mapped_column(_fk("company"), primary_key=True)
    exchange: Mapped[str] = mapped_column(String(8), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    open: Mapped[float | None] = mapped_column(Float)
    high: Mapped[float | None] = mapped_column(Float)
    low: Mapped[float | None] = mapped_column(Float)
    close: Mapped[float | None] = mapped_column(Float)
    prev_close: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    traded_value: Mapped[float | None] = mapped_column(Float)
    trades: Mapped[int | None] = mapped_column(Integer)
    delivery_qty: Mapped[int | None] = mapped_column(BigInteger)


class Shareholding(Timestamps, Base):
    __tablename__ = "shareholding"
    __table_args__ = (UniqueConstraint("company_id", "period_end", "category"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    period_end: Mapped[date] = mapped_column(Date)
    category: Mapped[str] = mapped_column(String(48))
    pct: Mapped[float | None] = mapped_column(Float)
    shares: Mapped[int | None] = mapped_column(BigInteger)
    holders: Mapped[int | None] = mapped_column(Integer)
    pledged_pct: Mapped[float | None] = mapped_column(Float)
    source_document_id: Mapped[int | None] = mapped_column(_fk("document", "SET NULL"))


class PledgeSnapshot(Timestamps, Base):
    __tablename__ = "pledge_snapshot"
    __table_args__ = (UniqueConstraint("company_id", "as_of"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    as_of: Mapped[date] = mapped_column(Date)
    promoter_holding_pct: Mapped[float | None] = mapped_column(Float)
    pledged_pct_of_promoter: Mapped[float | None] = mapped_column(Float)
    pledged_pct_of_total: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str | None] = mapped_column(String(32))


class InsiderTrade(Timestamps, Base):
    __tablename__ = "insider_trade"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    person_name: Mapped[str | None] = mapped_column(String(255))
    person_category: Mapped[str | None] = mapped_column(String(96))
    txn_type: Mapped[str] = mapped_column(String(32))  # buy | sell | pledge | revoke | other
    security_type: Mapped[str | None] = mapped_column(String(48))
    shares: Mapped[int | None] = mapped_column(BigInteger)
    value: Mapped[Decimal | None]
    txn_date_from: Mapped[date | None] = mapped_column(Date)
    txn_date_to: Mapped[date | None] = mapped_column(Date)
    disclosed_on: Mapped[date | None] = mapped_column(Date)
    mode: Mapped[str | None] = mapped_column(String(64))
    exchange: Mapped[str | None] = mapped_column(String(8))
    source_ref: Mapped[str] = mapped_column(String(160), unique=True)


class MarketDeal(Timestamps, Base):
    __tablename__ = "market_deal"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    deal_date: Mapped[date] = mapped_column(Date)
    exchange: Mapped[str] = mapped_column(String(8))
    deal_type: Mapped[str] = mapped_column(String(8))  # bulk | block
    client_name: Mapped[str | None] = mapped_column(String(255))
    side: Mapped[str | None] = mapped_column(String(8))  # buy | sell
    quantity: Mapped[int | None] = mapped_column(BigInteger)
    price: Mapped[float | None] = mapped_column(Float)
    source_ref: Mapped[str] = mapped_column(String(160), unique=True)


# --------------------------------------------------------------------------- risk data


class RatingAction(Timestamps, Base):
    __tablename__ = "rating_action"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    agency: Mapped[str] = mapped_column(String(32))
    instrument: Mapped[str | None] = mapped_column(Text)
    amount_cr: Mapped[Decimal | None]
    rating: Mapped[str | None] = mapped_column(String(48))
    outlook: Mapped[str | None] = mapped_column(String(32))
    watch: Mapped[str | None] = mapped_column(String(48))
    action: Mapped[str] = mapped_column(String(32))
    action_date: Mapped[date] = mapped_column(Date)
    issuer_not_cooperating: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    rationale_url: Mapped[str | None] = mapped_column(Text)
    document_id: Mapped[int | None] = mapped_column(_fk("document", "SET NULL"))
    source_ref: Mapped[str] = mapped_column(String(200), unique=True)


class SurveillanceStatus(Timestamps, Base):
    __tablename__ = "surveillance_status"
    __table_args__ = (UniqueConstraint("company_id", "exchange", "measure", "as_of"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    exchange: Mapped[str] = mapped_column(String(8))
    measure: Mapped[str] = mapped_column(String(32))
    stage: Mapped[str | None] = mapped_column(String(32))
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    as_of: Mapped[date] = mapped_column(Date)


class RegulatoryAction(Timestamps, Base):
    __tablename__ = "regulatory_action"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(_fk("company", "SET NULL"), index=True)
    person_id: Mapped[int | None] = mapped_column(_fk("person", "SET NULL"), index=True)
    regulator: Mapped[str] = mapped_column(String(16))
    action_type: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text)
    order_date: Mapped[date | None] = mapped_column(Date)
    amount: Mapped[Decimal | None]
    url: Mapped[str | None] = mapped_column(Text)
    document_id: Mapped[int | None] = mapped_column(_fk("document", "SET NULL"))
    entities: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    match_confidence: Mapped[float | None] = mapped_column(Float)
    match_status: Mapped[str] = mapped_column(String(16), server_default="needs_review")
    source_ref: Mapped[str] = mapped_column(String(200), unique=True)


class NewsItem(Timestamps, Base):
    __tablename__ = "news_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(_fk("company", "SET NULL"), index=True)
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text, unique=True)
    source: Mapped[str | None] = mapped_column(String(128))
    published_at: Mapped[datetime | None]
    summary: Mapped[str | None] = mapped_column(Text)
    event_type: Mapped[str | None] = mapped_column(String(48))
    tone: Mapped[float | None] = mapped_column(Float)


class IndustryStat(Timestamps, Base):
    __tablename__ = "industry_stat"
    __table_args__ = (UniqueConstraint("industry_key", "metric", "period_end", "source"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    industry_key: Mapped[str] = mapped_column(String(128), index=True)
    metric: Mapped[str] = mapped_column(String(64))
    period_end: Mapped[date] = mapped_column(Date)
    value: Mapped[float | None] = mapped_column(Float)
    unit: Mapped[str | None] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(128))
    url: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class ThirdPartyReport(Timestamps, Base):
    __tablename__ = "third_party_report"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(_fk("company", "SET NULL"), index=True)
    industry_key: Mapped[str | None] = mapped_column(String(128))
    publisher: Mapped[str | None] = mapped_column(String(128))
    report_type: Mapped[str] = mapped_column(String(16))  # broker | industry | consulting
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text, unique=True)
    published_on: Mapped[date | None] = mapped_column(Date)
    document_id: Mapped[int | None] = mapped_column(_fk("document", "SET NULL"))
    rating: Mapped[str | None] = mapped_column(String(16))
    target_price: Mapped[Decimal | None]
    summary: Mapped[str | None] = mapped_column(Text)


# --------------------------------------------------------------------------- LLM output


class ExtractedFact(Timestamps, Base):
    __tablename__ = "extracted_fact"
    __table_args__ = (Index("ix_extracted_fact_company_module_key", "company_id", "module", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"))
    document_id: Mapped[int] = mapped_column(_fk("document"), index=True)
    module: Mapped[str] = mapped_column(String(48))
    key: Mapped[str] = mapped_column(String(96))
    value: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    period_end: Mapped[date | None] = mapped_column(Date)
    quote: Mapped[str | None] = mapped_column(Text)
    page: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[float | None] = mapped_column(Float)
    validated: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    validation_note: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str] = mapped_column(String(96))
    prompt_version: Mapped[str] = mapped_column(String(32))


class Guidance(Timestamps, Base):
    __tablename__ = "guidance"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    made_in_document_id: Mapped[int] = mapped_column(_fk("document"))
    made_on: Mapped[date | None] = mapped_column(Date)
    speaker: Mapped[str | None] = mapped_column(String(255))
    metric: Mapped[str] = mapped_column(String(96))
    target_text: Mapped[str] = mapped_column(Text)
    target_low: Mapped[float | None] = mapped_column(Float)
    target_high: Mapped[float | None] = mapped_column(Float)
    unit: Mapped[str | None] = mapped_column(String(32))
    due_period_end: Mapped[date | None] = mapped_column(Date)
    quote: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    resolved_on: Mapped[date | None] = mapped_column(Date)
    resolution_document_id: Mapped[int | None] = mapped_column(_fk("document", "SET NULL"))
    resolution: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    model: Mapped[str | None] = mapped_column(String(96))
    prompt_version: Mapped[str | None] = mapped_column(String(32))


# --------------------------------------------------------------------------- results


class Flag(Timestamps, Base):
    __tablename__ = "flag"
    __table_args__ = (
        Index(
            "uq_flag_open_company_rule",
            "company_id",
            "rule_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    rule_id: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    first_seen: Mapped[datetime] = mapped_column(server_default=func.now())
    last_seen: Mapped[datetime] = mapped_column(server_default=func.now())
    status: Mapped[str] = mapped_column(String(16), server_default="open")


class Score(Timestamps, Base):
    __tablename__ = "score"
    __table_args__ = (UniqueConstraint("company_id", "as_of", "pillar"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(_fk("company"), index=True)
    as_of: Mapped[date] = mapped_column(Date)
    pillar: Mapped[str] = mapped_column(String(32))  # a pillar name or "total"
    value: Mapped[float | None] = mapped_column(Float)
    components: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class Report(Timestamps, Base):
    __tablename__ = "report"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int | None] = mapped_column(_fk("company"), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # company | weekly_digest | alerts
    as_of: Mapped[date] = mapped_column(Date)
    md_path: Mapped[str | None] = mapped_column(Text)
    pdf_path: Mapped[str | None] = mapped_column(Text)
    fact_pack_path: Mapped[str | None] = mapped_column(Text)
    score_total: Mapped[float | None] = mapped_column(Float)
    summary: Mapped[str | None] = mapped_column(Text)


class SourceHealth(Base):
    __tablename__ = "source_health"

    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), server_default="unknown")  # up | degraded | down
    last_success: Mapped[datetime | None]
    last_failure: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(Integer, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
