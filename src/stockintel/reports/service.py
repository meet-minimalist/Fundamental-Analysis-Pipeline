"""Report service (entry points for the job scheduler).

* ``build_company_report(isin, as_of)`` - fact pack + narrative + Markdown + PDF; files from
  ``Storage.report_paths(isin, as_of)``; one ``report`` row (kind ``company``)
* ``build_weekly_digest(as_of)`` - shortlist, new flags, rating changes, upcoming filings
  (``report`` row kind ``weekly_digest``, company_id null; files under ``reports/_digest/``)
* ``build_alerts(as_of, days=1)`` - daily alerts page (kind ``alerts``; files under ``reports/_alerts/``)
* ``build_reports(as_of, isins=None)`` - company reports for the pilot (or given ISINs)

Reports build without an LLM: the narrative is then marked "pending".
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core.config import load_yaml
from stockintel.core.db import session_scope
from stockintel.core.logging import get_logger
from stockintel.core.storage import Storage
from stockintel.reports.fact_pack import build_fact_pack, jsonable, load_previous_pack
from stockintel.reports.narrative import load_saved, write_narrative
from stockintel.reports.pdf import markdown_to_pdf
from stockintel.reports.render import render_alerts, render_company, render_digest

log = get_logger(__name__)

DIGEST_KEY = "_digest"
ALERTS_KEY = "_alerts"


def _write(paths: dict[str, Path], md: str, facts: dict[str, Any], title: str) -> int:
    paths["md"].write_text(md, encoding="utf-8")
    paths["facts"].write_text(json.dumps(facts, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return markdown_to_pdf(md, paths["pdf"], title=title)


def _save_report_row(session: Session, *, company_id: int | None, kind: str, as_of: date, paths: dict[str, Path],
                     score_total: float | None, summary: str) -> int:
    R = m.Report
    cond = [R.kind == kind, R.as_of == as_of]
    cond.append(R.company_id == company_id if company_id is not None else R.company_id.is_(None))
    session.execute(delete(R).where(*cond))
    row = R(company_id=company_id, kind=kind, as_of=as_of, md_path=str(paths["md"]), pdf_path=str(paths["pdf"]),
            fact_pack_path=str(paths["facts"]), score_total=score_total, summary=summary[:1000])
    session.add(row)
    session.flush()
    return row.id


def _summary_line(pack: dict[str, Any]) -> str:
    s = pack.get("scores") or {}
    fc = (pack.get("flags") or {}).get("counts") or {}
    total = s.get("total")
    cov = s.get("total_coverage")
    parts = [f"Score {total:.1f}" + (f" (coverage {cov * 100:.0f}%)" if cov is not None else "")
             if total is not None else "No score yet"]
    parts.append(f"{fc.get('exclude', 0)} exclude / {fc.get('warning', 0)} warning flags")
    if pack.get("changes"):
        parts.append(f"{len(pack['changes'])} change(s) since {pack.get('previous_as_of')}")
    return "; ".join(parts)


def build_company_report(isin: str, as_of: date, *, use_llm: bool = True, storage: Storage | None = None,
                         session: Session | None = None) -> dict[str, Any]:
    """Build the company report (md + pdf + facts.json) and save a report row. Returns paths and status."""
    if session is None:
        with session_scope() as s:
            return build_company_report(isin, as_of, use_llm=use_llm, storage=storage, session=s)
    storage = storage or Storage()
    previous = load_previous_pack(session, isin, as_of)
    pack = build_fact_pack(session, isin, as_of, previous=previous)
    narrative = load_saved(storage.root, isin, as_of, pack) or write_narrative(pack, use_llm=use_llm)
    pack["narrative"] = narrative
    md = render_company(pack, narrative)
    paths = storage.report_paths(isin, as_of)
    pages = _write(paths, md, pack, title=f"{pack['company']['name']} - {as_of}")
    company_id = session.scalar(select(m.Company.id).where(m.Company.isin == isin))
    summary = _summary_line(pack)
    report_id = _save_report_row(session, company_id=company_id, kind="company", as_of=as_of, paths=paths,
                                 score_total=(pack.get("scores") or {}).get("total"), summary=summary)
    narr_status = {k: v.get("status") for k, v in narrative.items()}
    return {"isin": isin, "report_id": report_id, "md": str(paths["md"]), "pdf": str(paths["pdf"]),
            "facts": str(paths["facts"]), "pages": pages, "summary": summary, "narrative": narr_status,
            "data_gaps": pack.get("data_gaps", []), "sources": len(pack.get("sources", []))}


def build_reports(as_of: date, isins: list[str] | None = None, *, use_llm: bool = True) -> dict[str, Any]:
    """Company reports for the pilot companies (or ``isins``). One failure does not stop the run."""
    if isins is None:
        with session_scope() as s:
            isins = [i for (i,) in s.execute(select(m.Company.isin).where(m.Company.in_pilot.is_(True))
                                             .order_by(m.Company.isin))]
    done, errors = [], {}
    for isin in isins:
        try:
            done.append(build_company_report(isin, as_of, use_llm=use_llm))
        except Exception as exc:
            log.exception("report failed for %s", isin)
            errors[isin] = f"{type(exc).__name__}: {exc}"
    return {"as_of": as_of.isoformat(), "built": len(done), "errors": errors, "reports": done}


# --------------------------------------------------------------------------- digest + alerts


def _flag_rows(session: Session, since: datetime, *, opened: bool = True, deep_only: bool = False) -> list[dict]:
    F, C = m.Flag, m.Company
    cond = [F.first_seen >= since, F.status == "open"] if opened else [F.status == "closed", F.updated_at >= since]
    if deep_only:
        cond.append(C.tier == "C")
    rows = session.execute(select(F, C).join(C, C.id == F.company_id).where(*cond)
                           .order_by((C.tier != "C"), F.severity, C.name)).all()
    sev = {"exclude": 0, "warning": 1, "info": 2}
    out = [{"company": c.name, "symbol": c.primary_symbol or c.isin, "isin": c.isin, "tier": c.tier,
            "severity": f.severity, "rule_id": f.rule_id, "title": f.title,
            "summary": (f.evidence or {}).get("summary", "")} for f, c in rows]
    out.sort(key=lambda x: (x["tier"] != "C", sev.get(x["severity"], 3), x["company"]))
    return out


def _rating_rows(session: Session, since: date, *, changes_only: bool, deep_only: bool = False) -> list[dict]:
    R, C = m.RatingAction, m.Company
    cond = [R.action_date >= since]
    if deep_only:
        cond.append(C.tier == "C")
    out, seen = [], set()
    for r, c in session.execute(select(R, C).join(C, C.id == R.company_id).where(*cond)
                                .order_by(R.action_date.desc(), C.name)).all():
        if changes_only and not (r.action in ("upgraded", "downgraded") or r.issuer_not_cooperating
                                 or (r.outlook or "").lower() == "negative"):
            continue
        key = (c.id, r.agency, r.action, r.rating, r.action_date)
        if key in seen:
            continue
        seen.add(key)
        out.append({"date": r.action_date.isoformat(), "company": c.name, "symbol": c.primary_symbol or c.isin,
                    "agency": r.agency, "action": r.action, "rating": r.rating, "outlook": r.outlook,
                    "inc": r.issuer_not_cooperating})
    return out[:100]


def digest_data(session: Session, as_of: date) -> dict[str, Any]:
    from stockintel.scoring.tiers import MIN_TOTAL_COVERAGE, latest_totals, shortlist

    cfg = load_yaml("scoring").get("shortlist") or {}
    since = datetime.combine(as_of - timedelta(days=7), datetime.min.time(), UTC)
    C, F, E = m.Company, m.Flag, m.ExpectedEvent
    totals = latest_totals(session, as_of)
    excl = dict(session.execute(select(F.company_id, func.count()).where(F.status == "open", F.severity == "exclude")
                                .group_by(F.company_id)).all())
    deep = {c.id: c for c in session.execute(select(C).where(C.tier == "C")).scalars()}
    top = sorted(((v, cid, comps) for cid, (v, _, comps) in totals.items() if v is not None and cid in deep),
                 key=lambda x: -x[0])[:15]
    upcoming = [{"due_date": e.due_date.isoformat(), "company": c.name, "symbol": c.primary_symbol or c.isin,
                 "event_type": e.event_type, "period_end": e.period_end.isoformat(), "status": e.status}
                for e, c in session.execute(
                    select(E, C).join(C, C.id == E.company_id)
                    .where(E.due_date >= as_of, E.due_date <= as_of + timedelta(days=14),
                           E.status.in_(["expected", "announced"]), C.tier == "C")
                    .order_by(E.due_date, C.name).limit(100)).all()]
    return {
        "as_of": as_of.isoformat(),
        "rules": {"min_total_score": float(cfg.get("min_total_score", 65)), "min_coverage": MIN_TOTAL_COVERAGE,
                  "exclude": list(cfg.get("exclude_if_flag_severity") or ["exclude"])},
        "scored": sum(1 for v, _, _ in totals.values() if v is not None),
        "tier_c": len(deep),
        "shortlist": shortlist(as_of, session=session),
        "top_scores": [{"name": deep[cid].name, "symbol": deep[cid].primary_symbol, "isin": deep[cid].isin,
                        "total": v, "coverage": comps.get("coverage"), "exclude_flags": int(excl.get(cid, 0))}
                       for v, cid, comps in top],
        "new_flags": _flag_rows(session, since, opened=True),
        "closed_flags": _flag_rows(session, since, opened=False),
        "rating_changes": _rating_rows(session, as_of - timedelta(days=7), changes_only=True),
        "upcoming": upcoming,
    }


def build_weekly_digest(as_of: date, *, storage: Storage | None = None, session: Session | None = None
                        ) -> dict[str, Any]:
    """Weekly "top ideas" digest (md + pdf + data json) and a report row (kind weekly_digest)."""
    if session is None:
        with session_scope() as s:
            return build_weekly_digest(as_of, storage=storage, session=s)
    storage = storage or Storage()
    s = session
    data = jsonable(digest_data(s, as_of))
    md = render_digest(data)
    paths = storage.report_paths(DIGEST_KEY, as_of)
    pages = _write(paths, md, data, title=f"Weekly digest {as_of}")
    summary = (f"{len(data['shortlist'])} shortlisted; {len(data['new_flags'])} new flags; "
               f"{len(data['rating_changes'])} rating changes; {len(data['upcoming'])} filings due")
    rid = _save_report_row(s, company_id=None, kind="weekly_digest", as_of=as_of, paths=paths, score_total=None,
                           summary=summary)
    return {"report_id": rid, "md": str(paths["md"]), "pdf": str(paths["pdf"]), "facts": str(paths["facts"]),
            "pages": pages, "summary": summary}


def alerts_data(session: Session, as_of: date, days: int = 1) -> dict[str, Any]:
    from stockintel.markets.india.announcement_rules import classify_announcement
    from stockintel.reports.fact_pack import IMPORTANT_TAGS

    since_dt = datetime.combine(as_of - timedelta(days=days), datetime.min.time(), UTC)
    C, S, A = m.Company, m.SurveillanceStatus, m.Announcement
    latest = dict(session.execute(select(S.exchange, func.max(S.as_of)).group_by(S.exchange)).all())
    surv = [{"company": c.name, "symbol": c.primary_symbol or c.isin, "exchange": x.exchange, "measure": x.measure,
             "stage": x.stage}
            for x, c in session.execute(select(S, C).join(C, C.id == S.company_id).where(
                C.tier == "C", S.measure.in_(["ASM_LT", "ASM_ST", "GSM", "ESM", "IBC"]))).all()
            if latest.get(x.exchange) == x.as_of]
    anns = []
    for a, c in session.execute(select(A, C).join(C, C.id == A.company_id)
                                .where(C.tier == "C", A.announced_at >= since_dt)
                                .order_by(A.announced_at.desc())).all():
        tags = set(a.classified_tags or []) or set(classify_announcement(a)[2])
        important = sorted(tags & (IMPORTANT_TAGS - {"results", "earnings_call", "investor_presentation"}))
        if important:
            anns.append({"date": a.announced_at.date().isoformat(), "company": c.name,
                         "symbol": c.primary_symbol or c.isin, "subject": a.subject or a.category or "",
                         "tags": important, "url": a.attachment_url})
    return {"as_of": as_of.isoformat(), "days": days, "new_flags": _flag_rows(session, since_dt, opened=True),
            "ratings": _rating_rows(session, as_of - timedelta(days=days), changes_only=False, deep_only=True),
            "surveillance": surv, "announcements": anns[:80]}


def build_alerts(as_of: date, days: int = 1, *, storage: Storage | None = None, session: Session | None = None
                 ) -> dict[str, Any]:
    """Daily alerts page (md + pdf + data json) and a report row (kind alerts)."""
    if session is None:
        with session_scope() as s:
            return build_alerts(as_of, days, storage=storage, session=s)
    storage = storage or Storage()
    s = session
    data = jsonable(alerts_data(s, as_of, days))
    md = render_alerts(data)
    paths = storage.report_paths(ALERTS_KEY, as_of)
    pages = _write(paths, md, data, title=f"Alerts {as_of}")
    summary = f"{len(data['new_flags'])} new flags; {len(data['ratings'])} rating actions"
    rid = _save_report_row(s, company_id=None, kind="alerts", as_of=as_of, paths=paths, score_total=None,
                           summary=summary)
    return {"report_id": rid, "md": str(paths["md"]), "pdf": str(paths["pdf"]), "pages": pages, "summary": summary}
