"""Business understanding (modules 1, 8, 9, 10, 12, 13, 14): run extractors, compute metrics, save.

``run_business(isin) -> dict`` is the entry point for the job scheduler:

1. **Extractors** (LLM; skipped cleanly when the LLM server is not available): business_profile,
   supply_chain, customers, order_book (order-driven companies only), capex, mna on the company's
   latest parsed documents (``DOC_LIMITS`` per document type). A document + module that already has
   facts of the current prompt version is not read again (``force=True`` reads it again). When an
   extractor finds nothing, a fact ``key = "not_disclosed"`` (validated = false) records that result.
2. **Analytics** (code only): capital allocation (XBRL), market share vs listed peers, order book +
   Reg 30 order wins, customers, supply chain, business profile (XBRL segments), M&A.
3. Metrics are saved with ``repository.save_metrics``; the summary dict is returned (JSON-ready).

``collect_industry_stats(...)`` fetches the industry adapters (``markets/india/industry``) and saves
``IndustryStatRecord`` rows with ``repository.save_industry_stats``.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from stockintel.analytics.business_profile import compute_business_profile
from stockintel.analytics.capital_allocation import capex_plans_vs_commissioning, compute_capital_allocation
from stockintel.analytics.customers import compute_customer_metrics
from stockintel.analytics.market_share import compute_market_share, peer_group_key, quarterly_revenue
from stockintel.analytics.mna import compute_mna
from stockintel.analytics.order_book import compute_order_book_metrics, is_order_driven
from stockintel.analytics.supply_chain import compute_supply_chain
from stockintel.analytics.timeseries import FinData, facts_to_frame
from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.contracts import Evidence, ExtractedFactRecord, IndustryStatRecord, MetricRecord
from stockintel.core.db import session_scope
from stockintel.core.logging import get_logger

log = get_logger(__name__)

MODULES = ("business_profile", "supply_chain", "customers", "order_book", "capex", "mna")
FACT_MODULES = (*MODULES, "reg30")
DOC_LIMITS = {"annual_report": 1, "presentation": 2, "transcript": 2, "offer_document": 1, "reg30_event": 5}
REVENUE_ITEMS = ("revenue_from_operations", "total_income")


# --------------------------------------------------------------------------- helpers


def _extractor_classes() -> dict[str, Any]:
    from stockintel.extract.business_profile import BusinessProfileExtractor
    from stockintel.extract.capex import CapexExtractor
    from stockintel.extract.customers import CustomersExtractor
    from stockintel.extract.mna import MnaExtractor
    from stockintel.extract.order_book import OrderBookExtractor
    from stockintel.extract.supply_chain import SupplyChainExtractor

    return {c.module: c for c in (BusinessProfileExtractor, SupplyChainExtractor, CustomersExtractor,
                                   OrderBookExtractor, CapexExtractor, MnaExtractor)}


def jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k.isoformat() if isinstance(k, date) else k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    return obj


def _company(session: Session, isin: str) -> m.Company | None:
    return session.scalar(select(m.Company).where(m.Company.isin == isin))


def _findata(session: Session, company: m.Company, basis: str | None = None) -> FinData | None:
    from stockintel.analytics.fin_service import load_inputs

    facts = load_inputs(session, company)["facts"]
    if not facts:
        return None
    fd = FinData(facts_to_frame(facts), basis=basis, template=company.accounting_template or "corporate",
                 fy_end_month=company.fy_end_month or 3)
    return None if fd.empty else fd


def _announcements(session: Session, company: m.Company) -> list[m.Announcement]:
    """By company id, ISIN or NSE symbol (old ISINs after a face-value split leave company_id empty)."""
    conds = [m.Announcement.company_id == company.id, m.Announcement.isin == company.isin]
    if company.primary_symbol:
        conds.append(m.Announcement.symbol == company.primary_symbol)
    return list(session.scalars(select(m.Announcement).where(or_(*conds)).order_by(m.Announcement.announced_at)))


def load_facts(session: Session, company_id: int, modules: Sequence[str] = FACT_MODULES) -> list[dict[str, Any]]:
    rows = session.scalars(select(m.ExtractedFact).where(
        m.ExtractedFact.company_id == company_id, m.ExtractedFact.module.in_(modules),
        m.ExtractedFact.validated.is_(True)))
    return [{"module": r.module, "key": r.key, "value": r.value or {}, "period_end": r.period_end, "quote": r.quote,
             "page": r.page, "document_id": r.document_id, "confidence": r.confidence} for r in rows]


def _market_cap(session: Session, company_id: int) -> float | None:
    return session.scalar(select(m.MetricValue.value).where(
        m.MetricValue.company_id == company_id, m.MetricValue.metric == "market_cap", m.MetricValue.value.is_not(None))
        .order_by(m.MetricValue.period_end.desc()).limit(1))


def _peer_revenues(session: Session, company: m.Company) -> tuple[dict[str, dict[date, float]], int, tuple[str, str | None]]:
    basic_n = session.scalar(select(func.count()).select_from(m.Company).where(
        m.Company.industry_basic == company.industry_basic)) if company.industry_basic else 0
    group = peer_group_key(company.industry_basic, company.industry, basic_n or 0)
    if group[1] is None:
        return {}, 0, group
    col = m.Company.industry_basic if group[0] == "industry_basic" else m.Company.industry
    peers = session.execute(select(m.Company.id, m.Company.isin, m.Company.accounting_template, m.Company.fy_end_month)
                            .where(col == group[1], m.Company.status == "active")).all()
    ids = {p.id: p for p in peers}
    rows = session.execute(select(
        m.FinancialFact.company_id, m.FinancialFact.period_end, m.FinancialFact.period_type, m.FinancialFact.basis,
        m.FinancialFact.statement, m.FinancialFact.line_item, m.FinancialFact.dimension, m.FinancialFact.value,
        m.FinancialFact.unit).where(m.FinancialFact.company_id.in_(list(ids)), m.FinancialFact.line_item.in_(REVENUE_ITEMS),
                                    m.FinancialFact.dimension == "")).mappings().all()
    by_company: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        by_company.setdefault(r["company_id"], []).append(dict(r))
    out: dict[str, dict[date, float]] = {}
    for cid, facts in by_company.items():
        p = ids[cid]
        fd = FinData(facts_to_frame(facts), template=p.accounting_template or "corporate", fy_end_month=p.fy_end_month or 3)
        rev = quarterly_revenue(fd)
        if rev:
            out[p.isin] = rev
    return out, len(peers), group


def _industry_stats(session: Session, company: m.Company) -> list[m.IndustryStat]:
    keys = [k for k in (company.industry_basic, company.industry, company.industry_sector) if k]
    if not keys:
        return []
    return list(session.scalars(select(m.IndustryStat).where(m.IndustryStat.industry_key.in_(keys))
                                .order_by(m.IndustryStat.period_end)))


# --------------------------------------------------------------------------- extractors


def llm_status() -> tuple[Any | None, str]:
    """(llm, note). llm is None when the gateway is not configured or the server does not answer."""
    try:
        from stockintel.llm.gateway import get_llm

        llm = get_llm()
        if not llm.is_available("extract"):
            return None, "LLM server not available"
        return llm, "ok"
    except Exception as exc:  # LLMUnavailable, config errors
        return None, f"LLM not available: {exc}"


def _latest_documents(session: Session, company_id: int) -> list[m.Document]:
    docs = session.scalars(select(m.Document).where(
        m.Document.company_id == company_id, m.Document.parse_status == "parsed",
        m.Document.doc_type.in_(list(DOC_LIMITS))).order_by(
        m.Document.period_end.desc().nulls_last(), m.Document.published_at.desc().nulls_last(), m.Document.id.desc()))
    out, count = [], {}
    for d in docs:
        if count.get(d.doc_type, 0) < DOC_LIMITS[d.doc_type]:
            out.append(d)
            count[d.doc_type] = count.get(d.doc_type, 0) + 1
    return out


def run_extractors(
    session: Session, company: m.Company, *, llm: Any | None = None, order_driven: bool = True,
    modules: Sequence[str] = MODULES, force: bool = False,
) -> dict[str, Any]:
    """Run the business extractors on the latest documents. Never raises for LLM problems."""
    from stockintel.extract.base import ExtractionInput, persist_facts
    from stockintel.llm.base import LLMError

    note = "ok"
    if llm is None:
        llm, note = llm_status()
    if llm is None:
        return {"status": "skipped", "reason": note}
    classes = _extractor_classes()
    report: dict[str, Any] = {"status": "ok", "documents": [], "facts": 0, "rejected": 0, "errors": []}
    for doc in _latest_documents(session, company.id):
        inp = None
        for module in modules:
            cls = classes[module]
            if doc.doc_type not in cls.doc_types or (module == "order_book" and not order_driven):
                continue
            done = session.scalar(select(func.count()).select_from(m.ExtractedFact).where(
                m.ExtractedFact.document_id == doc.id, m.ExtractedFact.module == module,
                m.ExtractedFact.prompt_version == cls.prompt.version))
            if done and not force:
                continue
            try:
                inp = inp or ExtractionInput.from_db(session, doc.id)
                res = cls().run(inp, llm)
            except LLMError as exc:  # server went away: stop cleanly
                report["status"] = "partial"
                report["errors"].append(f"{module} doc {doc.id}: {exc}")
                return report
            except Exception as exc:  # a bad document must not stop the others
                log.warning("business extractor %s on document %s failed: %s", module, doc.id, exc)
                report["errors"].append(f"{module} doc {doc.id}: {type(exc).__name__}: {exc}")
                continue
            if not res.facts and not res.rejected and not res.errors:
                # "not disclosed" is a result: record it, so this document + module is not read again
                res.rejected.append(ExtractedFactRecord(
                    module=module, key="not_disclosed", value={"windows": res.windows, "doc_type": doc.doc_type},
                    period_end=doc.period_end, evidence=Evidence(quote="", page=None), validated=False,
                    validation_note="no facts in the selected pages", model=res.model,
                    prompt_version=res.prompt_version))
            persist_facts(session, res, company_id=company.id, document_id=doc.id, include_rejected=True)
            report["facts"] += len(res.facts)
            report["rejected"] += len(res.rejected)
            report["errors"] += res.errors[:5]
            report["documents"].append({"document_id": doc.id, "doc_type": doc.doc_type, "module": module,
                                        "facts": len(res.facts), "rejected": len(res.rejected), "seconds": res.seconds})
    return report


# --------------------------------------------------------------------------- analytics


def compute_business(
    session: Session, company: m.Company, *, today: date | None = None
) -> tuple[list[MetricRecord], dict[str, Any]]:
    """All business metrics + summaries of one company (code only, no LLM)."""
    today = today or date.today()
    isin = company.isin
    fd = _findata(session, company)
    facts = load_facts(session, company.id)
    anns = _announcements(session, company)
    industry_cols = (company.industry_macro, company.industry_sector, company.industry, company.industry_basic)
    by_mod: dict[str, list[dict[str, Any]]] = {}
    for f in facts:
        by_mod.setdefault(f["module"], []).append(f)
    basis = fd.basis if fd is not None else "consolidated"
    stats = _industry_stats(session, company)

    records: list[MetricRecord] = []
    summary: dict[str, Any] = {}

    def run(name: str, fn: Any) -> None:
        try:
            recs, summ = fn()
            records.extend(recs)
            summary[name] = summ
        except Exception as exc:  # one module failing must not stop the others
            log.exception("business module %s failed for %s", name, isin)
            summary[name] = {"error": f"{type(exc).__name__}: {exc}"}

    run("business_profile", lambda: compute_business_profile(isin, fd, by_mod.get("business_profile", [])))
    if fd is not None:
        def cap() -> tuple[list[MetricRecord], dict[str, Any]]:
            recs, s = compute_capital_allocation(fd, isin, by_mod.get("capex", []))
            s["capex_plans"] = capex_plans_vs_commissioning(by_mod.get("capex", []), anns, today)
            return recs, s
        run("capital_allocation", cap)
    else:
        summary["capital_allocation"] = {"note": "no XBRL data"}
    run("order_book", lambda: compute_order_book_metrics(
        isin, fd=fd, facts=by_mod.get("order_book", []) + by_mod.get("reg30", []), announcements=anns,
        industry_cols=industry_cols, today=today))
    run("customers", lambda: compute_customer_metrics(
        isin, by_mod.get("customers", []), fd, today=today,
        fd_own=_findata(session, company, "standalone") if fd is not None and fd.basis == "consolidated" else fd))
    run("supply_chain", lambda: compute_supply_chain(
        isin, by_mod.get("supply_chain", []), fd, [s for s in stats if s.source == "tradestat"], today=today))

    def share() -> tuple[list[MetricRecord], dict[str, Any]]:
        revenues, n, group = _peer_revenues(session, company)
        return compute_market_share(isin, revenues, peer_count=n, group=group, basis=basis,
                                    claims=by_mod.get("business_profile", []),
                                    industry_stats=[s for s in stats if s.source != "tradestat"][-60:])
    run("market_share", share)
    run("mna", lambda: compute_mna(isin, announcements=anns, facts=by_mod.get("mna", []) + by_mod.get("reg30", []),
                                   fd=fd, market_cap=_market_cap(session, company.id), today=today, basis=basis))
    uniq: dict[tuple, MetricRecord] = {}
    for r in records:
        uniq[(r.period_end, r.period_type, r.basis, r.metric)] = r
    return list(uniq.values()), summary


def run_business(
    isin: str, *, session: Session | None = None, llm: Any | None = None, use_llm: bool = True,
    save: bool = True, force: bool = False, today: date | None = None,
) -> dict[str, Any]:
    """Run module H for one company: extractors (when the LLM is available), metrics, save. Returns a summary."""
    if session is None:
        with session_scope() as s:
            return run_business(isin, session=s, llm=llm, use_llm=use_llm, save=save, force=force, today=today)
    t0 = time.monotonic()
    company = _company(session, isin)
    if company is None:
        return {"isin": isin, "status": "unknown_isin"}
    order_wins = sum(1 for a in _announcements(session, company) if "order_win" in (a.classified_tags or []))
    has_ob = bool(session.scalar(select(func.count()).select_from(m.ExtractedFact).where(
        m.ExtractedFact.company_id == company.id, m.ExtractedFact.module == "order_book")))
    driven, _why = is_order_driven((company.industry_macro, company.industry_sector, company.industry,
                                    company.industry_basic), order_book_disclosed=has_ob, order_win_count=order_wins)
    if use_llm:
        llm_report = run_extractors(session, company, llm=llm, order_driven=driven or order_wins > 0, force=force)
    else:
        llm_report = {"status": "skipped", "reason": "use_llm=False"}
    records, modules = compute_business(session, company, today=today)
    saved = repo.save_metrics(session, records) if save and records else 0
    with_value = sorted({r.metric for r in records if r.value is not None})
    return jsonable({
        "isin": isin, "name": company.name, "status": "ok", "llm": llm_report, "metrics": len(records),
        "metrics_with_value": with_value, "saved": saved, "modules": modules,
        "seconds": round(time.monotonic() - t0, 2),
    })


def pilot_isins(session: Session) -> list[str]:
    return list(session.scalars(select(m.Company.isin).where(m.Company.in_pilot.is_(True)).order_by(m.Company.isin)))


# --------------------------------------------------------------------------- industry data


def collect_industry_stats(
    *, tradestat_year: int | None = None, industries: Iterable[str] | None = None,
    amfi_months: Sequence[tuple[int, int]] = (), ppac_years: Sequence[str] = (), save: bool = True,
) -> dict[str, Any]:
    """Fetch industry adapters and save the records. Each source fails on its own (reported, not raised)."""
    from stockintel.markets.india.industry import amfi_aum, ppac, tradestat

    out: dict[str, Any] = {}
    records: list[IndustryStatRecord] = []
    if tradestat_year is not None:
        n_before = len(records)
        for key in (industries or tradestat.INDUSTRY_HS):
            try:
                records += tradestat.collect_industry(key, tradestat_year)
            except Exception as exc:
                out.setdefault("errors", []).append(f"tradestat {key}: {exc}")
        out["tradestat"] = len(records) - n_before
    for y, mth in amfi_months:
        try:
            recs = amfi_aum.fetch_month(y, mth)
            records += recs
            out[f"amfi_{y}_{mth:02d}"] = len(recs)
        except Exception as exc:
            out.setdefault("errors", []).append(f"amfi {y}-{mth}: {exc}")
    for fy in ppac_years:
        try:
            recs = ppac.fetch_consumption(fy)
            records += recs
            out[f"ppac_{fy}"] = len(recs)
        except Exception as exc:
            out.setdefault("errors", []).append(f"ppac {fy}: {exc}")
    uniq = {(r.industry_key, r.metric, r.period_end, r.source): r for r in records}
    records = list(uniq.values())
    if save and records:
        with session_scope() as s:
            out["saved"] = repo.save_industry_stats(s, records)
    out["records"] = len(records)
    return out
