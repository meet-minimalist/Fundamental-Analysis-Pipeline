"""Management module runner: ``run_management(isin)`` (called by the job scheduler).

For one company:

1. Transcripts: tone (FinBERT or word list, always) and evasive answers (LLM); guidance (LLM)
   from transcripts and presentations, oldest first, so repeated guidance links to the first call.
2. Annual reports / AGM notices: director profiles and remuneration (LLM); without an LLM the
   DIN scan gives names + DINs. People are saved with ``repository.save_company_roles``.
3. Guidance ledger resolution (numbers in code; text targets with the LLM).
4. Metrics ``guidance_hit_rate``, ``tone_consistency``, ``transparency_score``, ``governance_score``
   (period type ``TTM`` at the latest quarter end with results), saved with ``repository.save_metrics``.

LLM steps are skipped cleanly when the LLM server is not available (``LLMUnavailable``); a
document is read by the LLM once (marker facts), unless ``force=True``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from stockintel.analytics import governance, guidance_ledger, tone, transparency
from stockintel.analytics.people import save_people
from stockintel.analytics.timeseries import FinData, facts_to_frame
from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.contracts import Evidence, ExtractedFactRecord, MetricRecord
from stockintel.core.db import session_scope
from stockintel.core.logging import get_logger
from stockintel.core.periods import previous_quarter_end
from stockintel.extract.base import ExtractionInput, ExtractionResult, persist_facts
from stockintel.extract.director_profiles import DirectorProfilesExtractor, scan_dins
from stockintel.extract.guidance import GuidanceExtractor, call_date, save_guidance, to_guidance_records
from stockintel.extract.management_tone import TONE_METHOD_VERSION, ToneScorer, extract_tone
from stockintel.extract.remuneration import RemunerationExtractor
from stockintel.llm.base import LLM, LLMError

log = get_logger(__name__)

MARKER_KEY = "_scan"


def _llm(llm: LLM | None, use_llm: bool | None) -> LLM | None:
    if use_llm is False:
        return None
    try:
        if llm is None:
            from stockintel.llm.gateway import get_llm

            llm = get_llm()
        check = getattr(llm, "is_available", None)
        if check is not None and not check("extract"):
            return None
        return llm
    except LLMError as exc:
        log.info("LLM not available: %s", exc)
        return None


def load_findata(session: Session, company: m.Company) -> FinData | None:
    rows = session.execute(
        select(m.FinancialFact.period_end, m.FinancialFact.period_type, m.FinancialFact.basis,
               m.FinancialFact.statement, m.FinancialFact.line_item, m.FinancialFact.dimension,
               m.FinancialFact.value, m.FinancialFact.unit).where(m.FinancialFact.company_id == company.id)
    ).mappings().all()
    if not rows:
        return None
    fd = FinData(facts_to_frame([dict(r) for r in rows]), template=company.accounting_template or "corporate",
                 fy_end_month=company.fy_end_month or 3)
    return None if fd.empty else fd


def _done(session: Session, document_id: int, module: str) -> dict[str, Any] | None:
    """Marker / summary value of a module on a document, or None when the module never ran there."""
    row = session.execute(
        select(m.ExtractedFact.key, m.ExtractedFact.value).where(
            m.ExtractedFact.document_id == document_id, m.ExtractedFact.module == module)
        .order_by(m.ExtractedFact.id).limit(50)
    ).all()
    if not row:
        return None
    for key, value in row:
        if key in (MARKER_KEY, "tone_summary"):
            return dict(value or {})
    return {}


def _marker(module: str, result: ExtractionResult, period_end: date | None) -> ExtractedFactRecord:
    return ExtractedFactRecord(
        module=module, key=MARKER_KEY, value={"items": len(result.facts), "rejected": len(result.rejected),
                                              "errors": result.errors[:5], "windows": result.windows},
        period_end=period_end, evidence=Evidence(quote="", page=None), validated=False,
        validation_note="run marker, not a fact", model=result.model[:96], prompt_version=result.prompt_version,
    )


def _docs(session: Session, company_id: int, types: Sequence[str]) -> list[m.Document]:
    rows = session.scalars(
        select(m.Document).where(m.Document.company_id == company_id, m.Document.doc_type.in_(list(types)),
                                 m.Document.parse_status == "parsed", m.Document.text_path.is_not(None))
    ).all()
    return sorted(rows, key=lambda d: (call_date(d.published_at, d.period_end) or date.min, d.id))


def run_management(
    isin: str,
    *,
    session: Session | None = None,
    llm: LLM | None = None,
    use_llm: bool | None = None,
    force: bool = False,
    as_of: date | None = None,
    scorer: ToneScorer | None = None,
) -> dict[str, Any]:
    """Run the management module for one company. Returns a summary dict (see module docstring)."""
    if session is None:
        with session_scope() as s:
            return run_management(isin, session=s, llm=llm, use_llm=use_llm, force=force, as_of=as_of, scorer=scorer)
    as_of = as_of or date.today()
    company = session.scalar(select(m.Company).where(m.Company.isin == isin))
    if company is None:
        return {"isin": isin, "status": "unknown_isin"}
    active_llm = _llm(llm, use_llm)
    out: dict[str, Any] = {"isin": isin, "symbol": company.primary_symbol, "llm": active_llm is not None,
                           "transcripts": 0, "tone_facts": 0, "guidance_new": 0, "guidance_repeated": 0,
                           "people_saved": 0, "remuneration_facts": 0, "errors": []}
    fy_end = company.fy_end_month or 3

    def llm_failed(exc: Exception, where: str) -> None:
        nonlocal active_llm
        out["errors"].append(f"{where}: {exc}"[:300])
        if type(exc).__name__ == "LLMUnavailable":
            active_llm = None

    # 1. transcripts and presentations
    for doc in _docs(session, company.id, ("transcript", "presentation")):
        made_on = call_date(doc.published_at, doc.period_end)
        try:
            inp = ExtractionInput.from_db(session, doc.id)
        except (LookupError, OSError) as exc:
            out["errors"].append(f"document {doc.id}: {exc}"[:300])
            continue
        if doc.doc_type == "transcript":
            out["transcripts"] += 1
            prev = _done(session, doc.id, "management_tone")
            if force or prev is None or (active_llm is not None and not prev.get("evasive_checked")) \
                    or prev.get("method_version") != TONE_METHOD_VERSION:
                try:
                    res = extract_tone(inp, llm=active_llm, use_llm=active_llm is not None, scorer=scorer)
                    out["tone_facts"] += persist_facts(session, res, company_id=company.id, document_id=doc.id)
                except LLMError as exc:
                    llm_failed(exc, f"tone {doc.id}")
        if active_llm is not None and (force or _done(session, doc.id, "guidance") is None):
            try:
                res = GuidanceExtractor().run(inp, active_llm)
                recs = to_guidance_records(res, inp, made_on, fy_end)
                saved = save_guidance(session, company.id, doc.id, recs)
                out["guidance_new"] += saved["new"]
                out["guidance_repeated"] += saved["repeated"]
                res.facts.append(_marker("guidance", res, inp.period_end))
                persist_facts(session, res, company_id=company.id, document_id=doc.id)
                if res.errors and not res.facts[:-1] and any("connect" in e.lower() for e in res.errors):
                    active_llm = None
            except LLMError as exc:
                llm_failed(exc, f"guidance {doc.id}")

    # 2. annual reports and AGM notices: people
    for doc in _docs(session, company.id, ("annual_report", "agm_notice")):
        try:
            inp = ExtractionInput.from_db(session, doc.id)
        except (LookupError, OSError) as exc:
            out["errors"].append(f"document {doc.id}: {exc}"[:300])
            continue
        prev = _done(session, doc.id, "people")
        llm_done = prev is not None and prev.get("source") == "llm"
        if not (force or prev is None or (active_llm is not None and not llm_done)):
            continue
        scan = scan_dins(inp.pages, inp.period_end)  # always: names + DINs without the LLM
        res = ExtractionResult("people", doc.id, "din-scan", "din-scan-v1")
        source = "din_scan"
        if active_llm is not None:
            try:
                res = DirectorProfilesExtractor().run(inp, active_llm)
                source = "llm"
                pay = RemunerationExtractor().run(inp, active_llm)
                pay.facts.append(_marker("remuneration", pay, inp.period_end))
                out["remuneration_facts"] += persist_facts(session, pay, company_id=company.id, document_id=doc.id) - 1
            except LLMError as exc:
                llm_failed(exc, f"people {doc.id}")
        facts = list(res.facts) + scan
        marker = _marker("people", res, inp.period_end)
        marker.value.update({"source": source, "din_scan": len(scan)})
        res.facts = [*facts, marker]
        persist_facts(session, res, company_id=company.id, document_id=doc.id)
        out["people_saved"] += save_people(session, isin, facts, doc.source_url)

    # 3. ledger
    fd = load_findata(session, company)
    try:
        ledger = guidance_ledger.resolve_company(session, company, fd, as_of, llm=active_llm)
    except LLMError as exc:
        llm_failed(exc, "ledger")
        ledger = guidance_ledger.resolve_company(session, company, fd, as_of, llm=None)
    out["ledger"] = {k: ledger[k] for k in ("resolved_now", "counts", "hit_rate", "misses_in_last_6")}

    # 4. metrics
    period_end = (fd.latest_quarter() if fd else None) or previous_quarter_end(as_of, fy_end)
    basis = fd.basis if fd else "standalone"
    items = [it for _, it in guidance_ledger.load_items(session, company.id)]
    metrics: list[MetricRecord] = [
        guidance_ledger.hit_rate_metric(isin, items, period_end, basis, fy_end_month=fy_end),
        tone.tone_metric(isin, tone.load_tones(session, company.id), fd, period_end, basis),
        transparency.compute(session, company, as_of, period_end, basis),
        governance.compute(session, company, fd, as_of, period_end, basis),
    ]
    repo.save_metrics(session, metrics)
    out["period_end"] = period_end.isoformat()
    out["metrics"] = {r.metric: r.value for r in metrics}
    out["llm"] = active_llm is not None or out["llm"]
    out["status"] = "ok"
    session.flush()
    return out


MANAGEMENT_MODULES = ("management_tone", "guidance", "people", "remuneration")


def store_module(session: Session, document_id: int, module: str, llm: LLM) -> ExtractionResult:
    """Run one management extractor on one document and store everything that belongs to it:
    tone summary, guidance ledger rows, people and roles, run markers.

    For readers that answer one module at a time (``stockintel.llm.handoff``). Nothing is stored when
    a window has no usable answer (``result.errors``). Call guidance documents in date order: a later
    document marks an earlier promise as repeated.
    """
    doc = session.get_one(m.Document, document_id)
    company = session.get_one(m.Company, doc.company_id)
    inp = ExtractionInput.from_db(session, document_id)
    ids = {"company_id": company.id, "document_id": document_id}
    if module == "management_tone":
        res = extract_tone(inp, llm=llm, use_llm=True)
        if not res.errors:
            persist_facts(session, res, **ids)
        return res
    extractor = {"guidance": GuidanceExtractor, "people": DirectorProfilesExtractor,
                 "remuneration": RemunerationExtractor}[module]()
    res = extractor.run(inp, llm)
    if res.errors:
        return res
    marker = _marker(module, res, inp.period_end)
    if module == "guidance":
        made_on = call_date(doc.published_at, doc.period_end)
        save_guidance(session, company.id, document_id,
                      to_guidance_records(res, inp, made_on, company.fy_end_month or 3))
    elif module == "people":
        scan = scan_dins(inp.pages, inp.period_end)
        marker.value.update({"source": "llm", "din_scan": len(scan)})
        res.facts += scan
        save_people(session, company.isin, res.facts, doc.source_url)
    persist_facts(session, replace(res, facts=[*res.facts, marker]), **ids)
    return res


def pilot_isins(session: Session) -> list[str]:
    return list(session.scalars(select(m.Company.isin).where(m.Company.in_pilot).order_by(m.Company.primary_symbol)))


def run_pilot(*, use_llm: bool | None = None, force: bool = False) -> list[dict[str, Any]]:
    with session_scope() as s:
        isins = pilot_isins(s)
    out = []
    for isin in isins:
        try:
            out.append(run_management(isin, use_llm=use_llm, force=force))
        except Exception as exc:  # one company must not stop the others
            log.exception("Management run failed for %s", isin)
            out.append({"isin": isin, "status": "failed", "error": str(exc)[:300]})
    return out
