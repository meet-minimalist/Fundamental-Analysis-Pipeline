"""Persistence of contract records (``stockintel.core.contracts``) into the database.

All writes are upserts on the table's unique key, so a job can run again safely.
Records that name an ISIN not in the ``company`` table are skipped and counted.

Shared file: only the integrator edits this file. Ask for a change in your report.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from stockintel.core import contracts as c
from stockintel.core import models as m
from stockintel.core.logging import get_logger

log = get_logger(__name__)

_BATCH = 500


def upsert(
    session: Session,
    model: type[m.Base],
    rows: Sequence[dict[str, Any]],
    conflict: Sequence[str],
    update: Sequence[str] | None = None,
    *,
    conflict_where: Any = None,
) -> int:
    """Insert rows; on conflict on ``conflict`` columns update ``update`` columns
    (default: all non-conflict columns present in the rows). Returns rows sent."""
    if not rows:
        return 0
    cols = list(rows[0].keys())
    update = [col for col in (update if update is not None else cols) if col not in conflict]
    for start in range(0, len(rows), _BATCH):
        batch = rows[start : start + _BATCH]
        stmt = pg_insert(model).values(list(batch))
        if update:
            stmt = stmt.on_conflict_do_update(
                index_elements=list(conflict),
                index_where=conflict_where,
                set_={col: stmt.excluded[col] for col in update},
            )
        else:
            stmt = stmt.on_conflict_do_nothing(index_elements=list(conflict), index_where=conflict_where)
        session.execute(stmt)
    return len(rows)


# --------------------------------------------------------------------------- companies


def company_ids(session: Session, isins: Iterable[str] | None = None) -> dict[str, int]:
    stmt = select(m.Company.isin, m.Company.id)
    if isins is not None:
        stmt = stmt.where(m.Company.isin.in_(list(set(isins))))
    return {isin: cid for isin, cid in session.execute(stmt)}


def company_ids_by_symbol(session: Session, exchange: str) -> dict[str, int]:
    stmt = select(m.Listing.symbol, m.Listing.company_id).where(m.Listing.exchange == exchange)
    return {sym: cid for sym, cid in session.execute(stmt)}


def save_companies(session: Session, records: Sequence[c.CompanyRecord]) -> dict[str, int]:
    """Upsert companies and their listings. Returns {isin: company_id}."""
    rows = []
    for r in records:
        primary = r.listings[0] if r.listings else None
        rows.append(
            {
                "isin": r.isin,
                "name": r.name,
                "cin": r.cin,
                "country": r.country,
                "primary_exchange": primary.exchange if primary else None,
                "primary_symbol": primary.symbol if primary else None,
                "industry_macro": r.industry_macro,
                "industry_sector": r.industry_sector,
                "industry": r.industry,
                "industry_basic": r.industry_basic,
                "size_category": r.size_category,
                "accounting_template": r.accounting_template,
                "face_value": r.face_value,
                "shares_outstanding": r.shares_outstanding,
                "status": r.status,
                "meta": r.meta,
            }
        )
    # Do not overwrite known values with None from a thinner source.
    upsert(session, m.Company, rows, ["isin"], update=["name", "country"])
    for r in rows:
        fill = {k: v for k, v in r.items() if v is not None and k not in ("isin", "meta")}
        # Defaults of CompanyRecord must not overwrite values that a better source set.
        if fill.get("accounting_template") == c.AccountingTemplate.CORPORATE:
            fill.pop("accounting_template")
        if fill.get("status") == "active":
            fill.pop("status")
        session.query(m.Company).filter(m.Company.isin == r["isin"]).update(fill)
    ids = company_ids(session, [r.isin for r in records])
    listing_rows = [
        {
            "company_id": ids[r.isin],
            "exchange": lst.exchange,
            "symbol": lst.symbol,
            "series_or_group": lst.series_or_group,
            "status": lst.status,
            "listed_on": lst.listed_on,
        }
        for r in records
        for lst in r.listings
    ]
    upsert(session, m.Listing, listing_rows, ["exchange", "symbol"])
    return ids


def _with_company(
    session: Session, records: Sequence[c._Rec], drop: Sequence[str] = ("isin",), rename: dict | None = None
) -> list[dict[str, Any]]:
    ids = company_ids(session, [r.isin for r in records if getattr(r, "isin", None)])
    rows, skipped = [], 0
    for r in records:
        data = r.model_dump()
        cid = ids.get(data.get("isin") or "")
        if cid is None:
            skipped += 1
            continue
        for key in drop:
            data.pop(key, None)
        for old, new in (rename or {}).items():
            data[new] = data.pop(old)
        data["company_id"] = cid
        rows.append(data)
    if skipped:
        log.debug("Skipped %d %s records with unknown ISIN", skipped, type(records[0]).__name__)
    return rows


# --------------------------------------------------------------------------- market data


def save_prices(session: Session, bars: Sequence[c.PriceBar]) -> int:
    ids_by_isin = company_ids(session, [b.isin for b in bars if b.isin])
    by_symbol: dict[str, dict[str, int]] = {}
    rows = []
    for b in bars:
        cid = ids_by_isin.get(b.isin or "")
        if cid is None:
            sym_map = by_symbol.setdefault(b.exchange, company_ids_by_symbol(session, b.exchange))
            cid = sym_map.get(b.symbol)
        if cid is None:
            continue
        data = b.model_dump(exclude={"isin", "symbol"})
        data["company_id"] = cid
        rows.append(data)
    return upsert(session, m.PriceDaily, rows, ["company_id", "exchange", "trade_date"])


def set_accounting_template(session: Session, isin: str, template: str) -> None:
    session.query(m.Company).filter(m.Company.isin == isin).update({"accounting_template": template})


def save_company_roles(session: Session, records: Sequence[c.CompanyRoleRecord]) -> int:
    """Upsert people (by DIN, else normalized name) and their roles in companies."""
    from stockintel.core.text import normalize_person_name

    ids = company_ids(session, [r.isin for r in records])
    n = 0
    for r in records:
        cid = ids.get(r.isin)
        if cid is None:
            continue
        norm = normalize_person_name(r.person.name)
        person = None
        if r.person.din:
            person = session.scalar(select(m.Person).where(m.Person.din == r.person.din))
        if person is None:
            person = session.scalar(
                select(m.Person).where(m.Person.normalized_name == norm, m.Person.din.is_(None))
            )
        if person is None:
            person = m.Person(name=r.person.name, normalized_name=norm, din=r.person.din, profile=r.person.profile)
            session.add(person)
            session.flush()
        else:
            if r.person.din and not person.din:
                person.din = r.person.din
            if r.person.profile:
                person.profile = {**(person.profile or {}), **r.person.profile}
        upsert(
            session,
            m.CompanyRole,
            [{
                "company_id": cid, "person_id": person.id, "role": r.role, "category": r.category,
                "start_date": r.start_date, "end_date": r.end_date, "end_reason": r.end_reason,
                "meta": {"source_url": r.source_url} if r.source_url else {},
            }],
            ["company_id", "person_id", "role"],
        )
        n += 1
    return n


def save_announcements(session: Session, records: Sequence[c.AnnouncementRecord]) -> int:
    """Upsert announcements. Company link: ISIN first, then (exchange, symbol) through the listing
    table (NSE sometimes sends an old ISIN of the company)."""
    ids = company_ids(session, [r.isin for r in records if r.isin])
    by_symbol: dict[str, dict[str, int]] = {}
    rows = []
    for r in records:
        data = r.model_dump(exclude={"company_name"})
        cid = ids.get(r.isin or "")
        if cid is None and r.symbol:
            sym_map = by_symbol.setdefault(r.exchange, company_ids_by_symbol(session, r.exchange))
            cid = sym_map.get(r.symbol)
        data["company_id"] = cid
        rows.append(data)
    return upsert(
        session,
        m.Announcement,
        rows,
        ["exchange", "exchange_ref"],
        update=["company_id", "subject", "body", "attachment_url", "category", "subcategory", "raw"],
    )


def save_financial_facts(session: Session, records: Sequence[c.FinancialFactRecord]) -> int:
    ids = company_ids(session, [r.isin for r in records])
    rows = []
    for r in records:
        cid = ids.get(r.isin)
        if cid is None:
            continue
        data = r.model_dump(exclude={"isin", "source_url"})
        if r.source_url:
            data["meta"] = {**data.get("meta", {}), "source_url": r.source_url}
        data["company_id"] = cid
        rows.append(data)
    return upsert(
        session,
        m.FinancialFact,
        rows,
        ["company_id", "period_end", "period_type", "basis", "statement", "line_item", "dimension"],
    )


def save_shareholding(session: Session, records: Sequence[c.ShareholdingRecord]) -> int:
    rows = _with_company(session, records, drop=("isin", "source_url"))
    n = upsert(session, m.Shareholding, rows, ["company_id", "period_end", "category"])
    sync_shares_outstanding(session, {r["company_id"] for r in rows})
    return n


def sync_shares_outstanding(session: Session, company_ids: Iterable[int] | None = None) -> None:
    """Set company.shares_outstanding from the latest 'total' shareholding row.

    No exchange list gives the share count; the quarterly shareholding pattern does."""
    ids = list(company_ids) if company_ids is not None else None
    if ids is not None and not ids:
        return
    where = "AND h.company_id = ANY(:ids)" if ids is not None else ""
    session.execute(
        text(
            f"""
            UPDATE company c SET shares_outstanding = t.shares
            FROM (
                SELECT DISTINCT ON (h.company_id) h.company_id, h.shares
                FROM shareholding h
                WHERE h.category = 'total' AND h.shares IS NOT NULL {where}
                ORDER BY h.company_id, h.period_end DESC
            ) t
            WHERE c.id = t.company_id AND c.shares_outstanding IS DISTINCT FROM t.shares
            """
        ),
        {"ids": ids} if ids is not None else {},
    )


def save_pledges(session: Session, records: Sequence[c.PledgeRecord]) -> int:
    rows = _with_company(session, records)
    return upsert(session, m.PledgeSnapshot, rows, ["company_id", "as_of"])


def save_insider_trades(session: Session, records: Sequence[c.InsiderTradeRecord]) -> int:
    rows = _with_company(session, records)
    return upsert(session, m.InsiderTrade, rows, ["source_ref"])


def save_market_deals(session: Session, records: Sequence[c.MarketDealRecord]) -> int:
    rows = _with_company(session, records, drop=("isin", "symbol"))
    return upsert(session, m.MarketDeal, rows, ["source_ref"])


def save_metrics(session: Session, records: Sequence[c.MetricRecord]) -> int:
    rows = _with_company(session, records)
    return upsert(session, m.MetricValue, rows, ["company_id", "period_end", "period_type", "basis", "metric"])


# --------------------------------------------------------------------------- risk data


def save_rating_actions(session: Session, records: Sequence[c.RatingActionRecord]) -> int:
    rows = _with_company(session, records, drop=("isin", "company_name"))
    return upsert(session, m.RatingAction, rows, ["source_ref"])


def save_surveillance(session: Session, records: Sequence[c.SurveillanceRecord]) -> int:
    ids_by_isin = company_ids(session, [r.isin for r in records if r.isin])
    rows = []
    for r in records:
        cid = ids_by_isin.get(r.isin or "")
        if cid is None and r.symbol:
            cid = company_ids_by_symbol(session, r.exchange).get(r.symbol)
        if cid is None:
            continue
        data = r.model_dump(exclude={"isin", "symbol"})
        data["company_id"] = cid
        rows.append(data)
    return upsert(session, m.SurveillanceStatus, rows, ["company_id", "exchange", "measure", "as_of"])


def save_regulatory_actions(session: Session, records: Sequence[c.RegulatoryActionRecord]) -> int:
    ids = company_ids(session, [r.isin for r in records if r.isin])
    rows = []
    for r in records:
        data = r.model_dump(exclude={"isin"})
        data["company_id"] = ids.get(r.isin or "")
        if data.get("match_status") is None:
            data["match_status"] = c.MatchStatus.CONFIRMED if data["company_id"] else c.MatchStatus.NEEDS_REVIEW
        rows.append(data)
    return upsert(
        session,
        m.RegulatoryAction,
        rows,
        ["source_ref"],
        update=["title", "order_date", "amount", "url", "entities", "company_id", "match_confidence", "match_status"],
    )


def save_news(session: Session, records: Sequence[c.NewsRecord]) -> int:
    ids = company_ids(session, [r.isin for r in records if r.isin])
    rows = []
    for r in records:
        data = r.model_dump(exclude={"isin"})
        data["company_id"] = ids.get(r.isin or "")
        rows.append(data)
    return upsert(session, m.NewsItem, rows, ["url"], update=["title", "summary"])


def save_industry_stats(session: Session, records: Sequence[c.IndustryStatRecord]) -> int:
    rows = [r.model_dump() for r in records]
    return upsert(session, m.IndustryStat, rows, ["industry_key", "metric", "period_end", "source"])


def save_third_party_reports(session: Session, records: Sequence[c.ThirdPartyReportRecord]) -> int:
    ids = company_ids(session, [r.isin for r in records if r.isin])
    rows = []
    for r in records:
        data = r.model_dump(exclude={"isin"})
        data["company_id"] = ids.get(r.isin or "")
        rows.append(data)
    return upsert(session, m.ThirdPartyReport, rows, ["url"])


# --------------------------------------------------------------------------- results


def save_scores(session: Session, records: Sequence[c.ScoreRecord]) -> int:
    rows = _with_company(session, records)
    return upsert(session, m.Score, rows, ["company_id", "as_of", "pillar"])


def save_flags(session: Session, records: Sequence[c.FlagRecord]) -> int:
    """Open or refresh flags. Closing flags is the red-flag engine's job."""
    rows = _with_company(session, records)
    now = datetime.now(UTC)
    for row in rows:
        row["last_seen"] = now
    from sqlalchemy import text

    return upsert(
        session,
        m.Flag,
        rows,
        ["company_id", "rule_id"],
        update=["severity", "title", "evidence", "last_seen"],
        conflict_where=text("status = 'open'"),
    )


def record_source_health(session: Session, source: str, ok: bool, error: str | None = None) -> None:
    now = datetime.now(UTC)
    row = session.get(m.SourceHealth, source) or m.SourceHealth(source=source, consecutive_failures=0)
    if ok:
        row.status, row.last_success, row.consecutive_failures = c.SourceStatus.UP, now, 0
    else:
        row.consecutive_failures = (row.consecutive_failures or 0) + 1
        row.last_failure, row.last_error = now, (error or "")[:2000]
        row.status = c.SourceStatus.DOWN if row.consecutive_failures >= 3 else c.SourceStatus.DEGRADED
    session.merge(row)
