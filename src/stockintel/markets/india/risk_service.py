"""Risk and reputation sync jobs: fetch (adapters) -> match to companies -> save (repository).

This is the only module of work package D that writes to the database. Every function:

* builds adapters with a ``health_hook`` that writes ``source_health`` in its own short session,
* matches entity names with ``entity_match.EntityMatcher`` (rule: name + second identifier ->
  confirmed; name only, high score -> needs_review; else rejected),
* saves with ``stockintel.core.repository`` (idempotent upserts), and
* returns a ``SyncResult`` (``dry_run=True`` fetches and matches but writes nothing).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.contracts import MatchStatus, NewsRecord, RatingActionRecord, RegulatoryActionRecord
from stockintel.core.db import session_scope
from stockintel.core.http import RobotsDisallowed
from stockintel.core.logging import get_logger
from stockintel.markets.india.entity_match import EntityMatcher, MatchResult

log = get_logger(__name__)


@dataclass
class SyncResult:
    name: str
    fetched: int = 0
    matched: int = 0
    saved: int = 0
    rows: list[dict[str, Any]] = field(default_factory=list)  # for display (CLI tables)
    errors: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)  # source -> ok | blocked | robots-disallowed | error


# --------------------------------------------------------------------------- helpers


def health_hook(source: str, ok: bool, error: str | None) -> None:
    """HttpClient health hook: record source health in its own short session."""
    try:
        with session_scope() as s:
            repo.record_source_health(s, source, ok, error)
    except Exception:  # never break a collector because health could not be written
        log.debug("could not record source health for %s", source, exc_info=True)


def _hook(dry_run: bool) -> Callable[[str, bool, str | None], None] | None:
    return None if dry_run else health_hook


def _source_status(exc: Exception) -> str:
    if isinstance(exc, RobotsDisallowed):
        # HttpClient also refuses when robots.txt could not be read at all (host unreachable)
        import socket
        from urllib.parse import urlsplit

        host = urlsplit(getattr(exc, "url", "") or "").hostname
        if host:
            try:
                socket.getaddrinfo(host, 443)
            except OSError:
                return f"unreachable (DNS lookup failed for {host}; robots.txt not readable)"
        return "robots-disallowed"
    code = getattr(exc, "status_code", None)
    if code in (401, 403, 429):
        return f"blocked (HTTP {code})"
    return f"error: {type(exc).__name__}: {exc}"[:200]


def target_companies(session: Session, isins: Iterable[str] | None = None) -> list[tuple[int, str, str]]:
    """(company_id, isin, name) of the requested ISINs, else pilot companies, else all."""
    stmt = select(m.Company.id, m.Company.isin, m.Company.name)
    if isins:
        stmt = stmt.where(m.Company.isin.in_(list(isins)))
    else:
        pilot = session.execute(stmt.where(m.Company.in_pilot.is_(True))).all()
        if pilot:
            return [tuple(r) for r in pilot]
    return [tuple(r) for r in session.execute(stmt.order_by(m.Company.id)).all()]


@dataclass
class _MatchedAction:
    record: RegulatoryActionRecord
    match: MatchResult | None


def match_regulatory(
    matcher: EntityMatcher, records: Sequence[RegulatoryActionRecord], *, symbol_index: int | None = None,
    title_search: bool = True,
) -> list[_MatchedAction]:
    """One output row per (record, matched company); unmatched records once with match None.

    ``symbol_index``: position in ``entities`` of an exchange symbol stated by the source.
    """
    out: list[_MatchedAction] = []
    for rec in records:
        matches: dict[str, MatchResult] = {}
        if symbol_index is not None and len(rec.entities) > symbol_index:
            name, sym = rec.entities[0], rec.entities[symbol_index]
            res = matcher.match_entity(name, symbol=sym)
            if res.accepted:
                matches[res.isin] = res
        else:
            for res in matcher.match_entities(rec.entities, context=rec.title):
                matches.setdefault(res.isin, res)
            for res in (matcher.find_in_text(rec.title) if title_search else []):
                if res.isin not in matches:
                    matches[res.isin] = res
        if not matches:
            out.append(_MatchedAction(rec, None))
            continue
        ranked = sorted(matches.values(), key=lambda r: (r.status != MatchStatus.CONFIRMED, -r.confidence))
        for i, res in enumerate(ranked):
            copy = rec.model_copy(update={"isin": res.isin,
                                          "source_ref": rec.source_ref if i == 0 else f"{rec.source_ref}#{res.isin}"})
            out.append(_MatchedAction(copy, res))
    return out


def save_matched_actions(session: Session, items: Sequence[_MatchedAction]) -> int:
    """Upsert regulatory actions, then set company_id / match_confidence / match_status."""
    if not items:
        return 0
    n = repo.save_regulatory_actions(session, [i.record for i in items])
    ids = repo.company_ids(session, [i.record.isin for i in items if i.record.isin])
    params = [
        {
            "ref": i.record.source_ref,
            "cid": ids.get(i.record.isin or "") if i.match else None,
            "conf": i.match.confidence if i.match else None,
            "status": str(i.match.status) if i.match else MatchStatus.REJECTED.value,
        }
        for i in items
    ]
    # TODO(shared): repository.save_regulatory_actions could take match fields directly.
    session.execute(
        text("UPDATE regulatory_action SET company_id = :cid, match_confidence = :conf, match_status = :status "
             "WHERE source_ref = :ref"),
        params,
    )
    return n


def _rows_from_actions(items: Sequence[_MatchedAction], limit: int = 200) -> list[dict[str, Any]]:
    rows = []
    for i in items:
        if i.match is None:
            continue
        rows.append({"date": i.record.order_date, "regulator": i.record.regulator, "type": i.record.action_type,
                     "company": i.match.company_name, "status": i.match.status,
                     "conf": i.match.confidence, "title": i.record.title[:90]})
    return rows[:limit]


# --------------------------------------------------------------------------- SEBI


def sync_sebi_orders(since: date | None = None, *, categories: Sequence[str] | None = None,
                     dry_run: bool = False) -> SyncResult:
    from stockintel.markets.india.sebi import SebiOrders

    since = since or (date.today() - timedelta(days=7))
    res = SyncResult("sebi_orders")
    sebi = SebiOrders(health_hook=_hook(dry_run))
    try:
        records = sebi.orders(since, categories)
        res.sources["sebi"] = "ok"
    except Exception as exc:
        res.sources["sebi"] = _source_status(exc)
        res.errors.append(str(exc))
        return res
    finally:
        sebi.close()
    return _finish_regulatory(res, records, dry_run=dry_run)


def _finish_regulatory(res: SyncResult, records: list[RegulatoryActionRecord], *, dry_run: bool,
                       symbol_index: int | None = None, keep_unmatched: bool = True,
                       title_search: bool = True) -> SyncResult:
    res.fetched = len(records)
    with session_scope() as s:
        matcher = EntityMatcher.from_session(s)
        items = match_regulatory(matcher, records, symbol_index=symbol_index, title_search=title_search)
        if not keep_unmatched:
            items = [i for i in items if i.match]
        res.matched = sum(1 for i in items if i.match)
        res.rows = _rows_from_actions(items)
        if not dry_run:
            res.saved = save_matched_actions(s, items)
    return res


# --------------------------------------------------------------------------- exchange fines


def sync_exchange_fines(*, dry_run: bool = False) -> SyncResult:
    """NSE SOP fines and NSE promoter-freeze / Z-category list (only rows of known companies are saved)."""
    from stockintel.markets.india.exchange_actions import NseExchangeActions

    res = SyncResult("exchange_fines")
    nse = NseExchangeActions(health_hook=_hook(dry_run))
    records: list[RegulatoryActionRecord] = []
    z_records = []
    try:
        try:
            records += nse.sop_fines()
            res.sources["nse_sop_fines"] = "ok"
        except Exception as exc:
            res.sources["nse_sop_fines"] = _source_status(exc)
            res.errors.append(str(exc))
        try:
            nc = nse.noncompliant()
            records += nc.actions
            z_records = nc.z_category
            res.sources["nse_noncompliant"] = "ok"
        except Exception as exc:
            res.sources["nse_noncompliant"] = _source_status(exc)
            res.errors.append(str(exc))
    finally:
        nse.close()
    res = _finish_regulatory(res, records, dry_run=dry_run, symbol_index=1, keep_unmatched=False)
    if z_records and not dry_run:
        with session_scope() as s:
            res.saved += repo.save_surveillance(s, dedupe_surveillance(EntityMatcher.from_session(s), z_records))
    return res


# --------------------------------------------------------------------------- surveillance


def sync_surveillance(*, today: date | None = None, dry_run: bool = False) -> SyncResult:
    from stockintel.markets.india.surveillance import NseSurveillance

    res = SyncResult("surveillance")
    nse = NseSurveillance(health_hook=_hook(dry_run))
    try:
        records = nse.collect(today)
        res.sources["nse_surveillance"] = "ok"
    except Exception as exc:
        res.sources["nse_surveillance"] = _source_status(exc)
        res.errors.append(str(exc))
        return res
    finally:
        nse.close()
    res.sources["bse_surveillance"] = "not implemented"
    res.fetched = len(records)
    with session_scope() as s:
        matcher = EntityMatcher.from_session(s)
        keep = dedupe_surveillance(matcher, records)
        for r in keep:
            ref = matcher.by_isin(r.isin) if r.isin else matcher.by_symbol(r.symbol or "")
            res.matched += 1
            res.rows.append({"exchange": r.exchange, "symbol": r.symbol, "company": ref.name if ref else "",
                             "measure": r.measure, "stage": r.stage, "as_of": r.as_of})
        if not dry_run:
            res.saved = repo.save_surveillance(s, keep)
    return res


def dedupe_surveillance(matcher: EntityMatcher, records: Sequence[Any]) -> list[Any]:
    """Known companies only, one record per (company, exchange, measure, as_of) - the table's key."""
    out: dict[tuple, Any] = {}
    for r in records:
        ref = (matcher.by_isin(r.isin) if r.isin else None) or matcher.by_symbol(r.symbol or "")
        if ref is None:
            continue
        out.setdefault((ref.isin, r.exchange, r.measure, r.as_of), r)
    return list(out.values())


# --------------------------------------------------------------------------- AMFI


def sync_amfi_categories(*, dry_run: bool = False) -> SyncResult:
    """Set ``company.size_category`` (large/mid/small) and ``company.meta['amfi']`` from AMFI's list."""
    from stockintel.markets.india.amfi import AmfiCategorisation

    res = SyncResult("amfi_categories")
    amfi = AmfiCategorisation(health_hook=_hook(dry_run))
    try:
        period, url, rows = amfi.latest()
        res.sources["amfi"] = "ok"
    except Exception as exc:
        res.sources["amfi"] = _source_status(exc)
        res.errors.append(str(exc))
        return res
    finally:
        amfi.close()
    res.fetched = len(rows)
    with session_scope() as s:
        known = repo.company_ids(s, [r.isin for r in rows])
        hits = [r for r in rows if r.isin in known]
        res.matched = len(hits)
        res.rows = [{"isin": r.isin, "company": r.company_name, "category": r.category, "rank": r.rank,
                     "avg_mcap_cr": round(r.avg_market_cap_cr or 0, 1)} for r in hits]
        if not dry_run and hits:
            s.execute(
                text("UPDATE company SET size_category = :cat, "
                     "meta = coalesce(meta, '{}'::jsonb) || jsonb_build_object('amfi', cast(:info AS jsonb)) "
                     "WHERE isin = :isin"),
                [{"isin": r.isin, "cat": r.category,
                  "info": json.dumps({"rank": r.rank, "avg_market_cap_cr": r.avg_market_cap_cr,
                                      "category": r.category, "period_end": period.isoformat(), "url": url})}
                 for r in hits],
            )
            res.saved = len(hits)
    return res


# --------------------------------------------------------------------------- ratings


def sync_ratings(isins: Iterable[str] | None = None, *, agencies: Sequence[str] | None = None,
                 details: int = 2, dry_run: bool = False) -> SyncResult:
    """Rating actions per company from the CRA adapters. Only records whose agency company name
    matches the target company (needs_review or better) are kept. ``details`` = number of newest
    ICRA rationale PDFs read per company to get the rating symbol."""
    from stockintel.markets.india.cra import ADAPTERS, NOT_COLLECTED

    res = SyncResult("ratings")
    for key, why in NOT_COLLECTED.items():
        res.sources[f"cra_{key}"] = "not implemented: " + why
    with session_scope() as s:
        matcher = EntityMatcher.from_session(s)
        targets = target_companies(s, isins)
    adapters = {k: ADAPTERS[k](health_hook=_hook(dry_run)) for k in (agencies or ADAPTERS)}
    records: list[RatingActionRecord] = []
    try:
        for key, adapter in adapters.items():
            ok = True
            for _cid, isin, name in targets:
                def accept(n: str, _isin=isin) -> bool:
                    r = matcher.match_entity(n)
                    return r.accepted and r.isin == _isin
                try:
                    if key == "indiaratings":
                        found = adapter.company_actions(name, accept=accept)
                    else:
                        found = adapter.company_actions(name)
                except Exception as exc:
                    res.errors.append(f"{key} {name}: {exc}")
                    res.sources[adapter.source] = _source_status(exc)
                    ok = False
                    if isinstance(exc, RobotsDisallowed) or getattr(exc, "status_code", None) in (401, 403):
                        break
                    continue
                res.fetched += len(found)
                mine = [r.model_copy(update={"isin": isin}) for r in found if accept(r.company_name)]
                if key == "icra":
                    for r in sorted(mine, key=lambda x: x.action_date, reverse=True)[:details]:
                        if not r.rating:
                            try:
                                adapter.fill_rating(r)
                            except Exception as exc:
                                res.errors.append(f"icra pdf {r.source_ref}: {exc}")
                records.extend(mine)
            if ok:
                res.sources[adapter.source] = "ok"
    finally:
        for a in adapters.values():
            a.close()
    res.matched = len(records)
    res.rows = [{"date": r.action_date, "agency": r.agency, "company": r.company_name, "rating": r.rating,
                 "outlook": r.outlook, "action": r.action, "INC": r.issuer_not_cooperating} for r in records]
    if not dry_run and records:
        with session_scope() as s:
            res.saved = repo.save_rating_actions(s, list({r.source_ref: r for r in records}.values()))
    return res


# --------------------------------------------------------------------------- IBBI


def sync_ibbi(since: date | None = None, isins: Iterable[str] | None = None, *, search_companies: bool = True,
              dry_run: bool = False) -> SyncResult:
    """Recent IBBI public announcements, plus a name search for each target company."""
    from stockintel.markets.india.entity_match import normalize_company_name
    from stockintel.markets.india.ibbi import IbbiAnnouncements

    since = since or (date.today() - timedelta(days=14))
    res = SyncResult("ibbi")
    ibbi = IbbiAnnouncements(health_hook=_hook(dry_run))
    records: list[RegulatoryActionRecord] = []
    try:
        records += ibbi.recent(since)
        if search_companies:
            with session_scope() as s:
                targets = target_companies(s, isins)
            for _cid, _isin, name in targets:
                core = " ".join(normalize_company_name(name).split()[:2])
                if core:
                    records += ibbi.search(core)
        res.sources["ibbi"] = "ok"
    except Exception as exc:
        res.sources["ibbi"] = _source_status(exc)
        res.errors.append(str(exc))
    finally:
        ibbi.close()
    records = list({r.source_ref: r for r in records}.values())
    # the title also names the applicant (often a listed creditor): match the debtor only
    return _finish_regulatory(res, records, dry_run=dry_run, title_search=False)


# --------------------------------------------------------------------------- news


def sync_news(isins: Iterable[str] | None = None, days: int = 7, *, business_feeds: bool = True,
              per_company: bool = True, dry_run: bool = False) -> SyncResult:
    from stockintel.markets.india.entity_match import normalize_company_name
    from stockintel.markets.india.news import NewsCollector, dedupe

    res = SyncResult("news")
    with session_scope() as s:
        matcher = EntityMatcher.from_session(s)
        targets = target_companies(s, isins)
    collector = NewsCollector(health_hook=_hook(dry_run))
    out: list[NewsRecord] = []
    try:
        if per_company and targets:
            try:  # one probe: Google News RSS is robots-disallowed today
                collector.google_news(targets[0][2], days)
                res.sources["google_news"] = "ok"
                google_ok = True
            except Exception as exc:
                res.sources["google_news"] = _source_status(exc)
                google_ok = False
            for _cid, isin, name in targets:
                query = normalize_company_name(name).title()
                try:
                    items = collector.google_news(query, days) if google_ok else collector.bing_news(query, days)
                    res.sources.setdefault("bing_news" if not google_ok else "google_news", "ok")
                except Exception as exc:
                    res.sources["bing_news"] = _source_status(exc)
                    res.errors.append(f"news {name}: {exc}")
                    if isinstance(exc, RobotsDisallowed):
                        break
                    continue
                res.fetched += len(items)
                for it in items:
                    hits = matcher.find_in_text(f"{it.title}. {it.summary or ''}")
                    if any(h.isin == isin for h in hits):
                        out.append(it.model_copy(update={"isin": isin}))
        if business_feeds:
            items, status = collector.business_feeds(days)
            res.sources.update({f"rss:{k}": v for k, v in status.items()})
            res.fetched += len(items)
            for it in items:
                for h in matcher.find_in_text(f"{it.title}. {it.summary or ''}"):
                    out.append(it.model_copy(update={"isin": h.isin}))
    finally:
        collector.close()
    out = dedupe(out)
    res.matched = len(out)
    names = {isin: name for _c, isin, name in targets}
    res.rows = [{"published": r.published_at, "company": names.get(r.isin, r.isin), "source": r.source,
                 "title": r.title[:90]} for r in out]
    if not dry_run and out:
        with session_scope() as s:
            res.saved = repo.save_news(s, list({r.url: r for r in out}.values()))
    return res
