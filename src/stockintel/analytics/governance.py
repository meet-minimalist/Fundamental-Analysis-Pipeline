"""Governance score (module 6): 0-100 from documented components. No LLM.

Components (sub-score 0..1, weight). Components without data are left out and the other weights
are scaled up; ``coverage`` = share of the total weight with data.

| component            | weight | sub-score |
|----------------------|--------|-----------|
| board_independence   | 0.20 | independent directors / directors: >= 50 % -> 1; 33-50 % -> 0.6-1 (linear); < 33 % -> 0-0.6 |
| ceo_chair_split      | 0.10 | chair is independent -> 1; non-executive chair -> 0.7; chair is also MD / CEO -> 0.3 |
| women_director       | 0.05 | at least one woman director -> 1, else 0 |
| pay_vs_profit        | 0.10 | executive / KMP pay as % of PAT: <= 2 % -> 1, >= 10 % -> 0 (linear); pay with a loss -> 0 |
| auditor              | 0.10 | auditor resigned with concerns -> 0; other resignation -> 0.4; > 1 auditor change in 3 years -> 0.6; else 1 |
| related_party        | 0.10 | related-party transactions as % of revenue: <= 5 % -> 1, >= 20 % -> 0 (linear) |
| pledge               | 0.15 | promoter pledge % of promoter holding: 0 -> 1, >= 50 % -> 0 (linear) |
| exchange_fines       | 0.05 | 1 - SOP fines in 3 years / 3 |
| resignations         | 0.10 | 1 - 0.3 x independent-director resignations - 0.15 x (CFO changes - 1) - 0.15 x (CS changes - 1) |
| people_regulatory    | 0.05 | confirmed SEBI/IBBI action against a person -> 0; name-only match -> 0.7; each directorship in an insolvent / inactive company -0.3 |

Board data: ``company_role`` (governance XBRL or annual-report profiles). Women: profile
``gender`` or the title (Ms / Mrs / Smt) in the governance XBRL profile.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from stockintel.analytics.people import (
    PersonInfo,
    company_people,
    load_pay_facts,
    pay_vs_profit,
    people_summary,
)
from stockintel.analytics.timeseries import FinData, metric
from stockintel.core import models as m
from stockintel.core.contracts import MetricRecord
from stockintel.core.periods import add_months, fiscal_year, fiscal_year_end

WEIGHTS: dict[str, float] = {
    "board_independence": 0.20, "ceo_chair_split": 0.10, "women_director": 0.05, "pay_vs_profit": 0.10,
    "auditor": 0.10, "related_party": 0.10, "pledge": 0.15, "exchange_fines": 0.05, "resignations": 0.10,
    "people_regulatory": 0.05,
}
RPT_METRICS = ("related_party_pct_revenue", "rpt_pct_revenue")


@dataclass
class GovernanceInputs:
    directors: int | None = None
    independent: int | None = None
    chair: str | None = None  # independent | non_executive | executive (also MD/CEO) | None
    women: int | None = None
    pay_pct_pat: float | None = None
    pay_with_loss: bool = False
    auditor_resigned_with_concerns: bool | None = None
    auditor_resignations: int | None = None
    auditor_changes: int | None = None
    rpt_pct_revenue: float | None = None
    pledge_pct: float | None = None
    fines: int | None = None
    id_resignations: int | None = None
    cfo_changes: int | None = None
    cs_changes: int | None = None
    person_actions_confirmed: int | None = None
    person_actions_review: int | None = None
    distressed_directorships: int | None = None


def _lin(x: float, good: float, bad: float) -> float:
    """1 at ``good``, 0 at ``bad``, linear between (works for both directions)."""
    if good == bad:
        return 1.0
    t = (x - bad) / (good - bad)
    return max(0.0, min(1.0, t))


def _c(name: str, score: float | None, **detail: Any) -> dict[str, Any]:
    return {"score": None if score is None else round(max(0.0, min(1.0, score)), 3), "weight": WEIGHTS[name],
            **{k: v for k, v in detail.items() if v is not None}}


def components(g: GovernanceInputs) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if g.directors and g.independent is not None:
        pct = 100.0 * g.independent / g.directors
        s = 1.0 if pct >= 50 else (0.6 + 0.4 * (pct - 33.3) / 16.7 if pct >= 33.3 else 0.6 * pct / 33.3)
        out["board_independence"] = _c("board_independence", s, independent_pct=round(pct, 1), directors=g.directors)
    else:
        out["board_independence"] = _c("board_independence", None, note="no board data")
    chair_score = {"independent": 1.0, "non_executive": 0.7, "executive": 0.3}.get(g.chair or "")
    out["ceo_chair_split"] = _c("ceo_chair_split", chair_score, chair=g.chair)
    out["women_director"] = _c("women_director", None if g.women is None else (1.0 if g.women > 0 else 0.0), women=g.women)
    if g.pay_with_loss:
        out["pay_vs_profit"] = _c("pay_vs_profit", 0.0, note="executive pay while the company made a loss")
    else:
        out["pay_vs_profit"] = _c("pay_vs_profit", None if g.pay_pct_pat is None else _lin(g.pay_pct_pat, 2.0, 10.0),
                                  pay_pct_pat=g.pay_pct_pat)
    if g.auditor_resigned_with_concerns is None and g.auditor_changes is None:
        out["auditor"] = _c("auditor", None, note="no announcement history")
    else:
        s = 1.0
        if g.auditor_resigned_with_concerns:
            s = 0.0
        elif g.auditor_resignations:
            s = 0.4
        elif (g.auditor_changes or 0) > 1:
            s = 0.6
        out["auditor"] = _c("auditor", s, resignations=g.auditor_resignations, changes=g.auditor_changes,
                            with_concerns=g.auditor_resigned_with_concerns)
    out["related_party"] = _c("related_party", None if g.rpt_pct_revenue is None else _lin(g.rpt_pct_revenue, 5.0, 20.0),
                              rpt_pct_revenue=g.rpt_pct_revenue)
    out["pledge"] = _c("pledge", None if g.pledge_pct is None else _lin(g.pledge_pct, 0.0, 50.0), pledge_pct=g.pledge_pct)
    out["exchange_fines"] = _c("exchange_fines", None if g.fines is None else 1 - g.fines / 3, count_3y=g.fines)
    if g.id_resignations is None and g.cfo_changes is None and g.cs_changes is None:
        out["resignations"] = _c("resignations", None, note="no announcement history")
    else:
        s = 1 - 0.3 * (g.id_resignations or 0) - 0.15 * max(0, (g.cfo_changes or 0) - 1) \
            - 0.15 * max(0, (g.cs_changes or 0) - 1)
        out["resignations"] = _c("resignations", s, independent_director=g.id_resignations, cfo_changes=g.cfo_changes,
                                 cs_changes=g.cs_changes)
    if g.person_actions_confirmed is None:
        out["people_regulatory"] = _c("people_regulatory", None, note="no people data")
    else:
        s = 0.0 if g.person_actions_confirmed else (0.7 if g.person_actions_review else 1.0)
        s -= 0.3 * (g.distressed_directorships or 0)
        out["people_regulatory"] = _c("people_regulatory", s, confirmed=g.person_actions_confirmed,
                                      needs_review=g.person_actions_review, distressed=g.distressed_directorships)
    return out


def score(comps: dict[str, dict[str, Any]]) -> tuple[float | None, float]:
    avail = [(c["score"], c["weight"]) for c in comps.values() if c["score"] is not None]
    w = sum(wt for _, wt in avail)
    if not avail or w == 0:
        return None, 0.0
    return round(100.0 * sum(s * wt for s, wt in avail) / w, 2), round(w / sum(WEIGHTS.values()), 3)


def governance_metric(isin: str, g: GovernanceInputs, period_end: date, basis: str,
                      extra: dict[str, Any] | None = None) -> MetricRecord:
    comps = components(g)
    value, coverage = score(comps)
    return metric(isin, "governance_score", value, period_end, "TTM", basis, "score", "no governance inputs",
                  components=comps, coverage=coverage, **(extra or {}))


# --------------------------------------------------------------------------- database


def board_facts(people: list[PersonInfo]) -> dict[str, Any]:
    current = [p for p in people if p.current]
    directors = [p for p in current if p.roles & {"director", "independent_director", "md", "chairman", "ceo"}
                 and not p.roles <= {"ceo"}]
    independent = [p for p in directors if "independent_director" in p.roles]
    chair = next((p for p in directors if "chairman" in p.roles), None)
    chair_kind = None
    if chair is not None:
        if "independent_director" in chair.roles:
            chair_kind = "independent"
        elif chair.roles & {"md", "ceo"} or (chair.profile.get("category") or "").lower().startswith("executive"):
            chair_kind = "executive"
        else:
            chair_kind = "non_executive"
    women = 0
    known = False
    for p in directors:
        gender = p.profile.get("gender")
        title = (p.profile.get("title") or "").strip().lower().rstrip(".")
        if gender or title:
            known = True
        if gender == "female" or title in ("ms", "mrs", "smt", "miss"):
            women += 1
    return {"directors": len(directors) or None, "independent": len(independent) if directors else None,
            "chair": chair_kind, "women": women if known or women else None}


def load_inputs(session: Session, company: m.Company, fd: FinData | None, as_of: date) -> tuple[GovernanceInputs, dict]:
    people = company_people(session, company.id)
    board = board_facts(people)
    ps = people_summary(session, company, as_of)
    res = ps["resignations"]
    have_events = res.get("data_since") is not None
    pay, pay_period = load_pay_facts(session, company.id)
    pat = None
    if fd is not None and not fd.empty and pay_period:
        fy_end = fiscal_year_end(fiscal_year(pay_period, fd.fy_end_month), fd.fy_end_month)
        pat = fd.fy("pat", fy_end).value
    pvp = pay_vs_profit(pay, pat) if pay else {}
    pledge = session.execute(
        select(m.MetricValue.value).where(m.MetricValue.company_id == company.id, m.MetricValue.metric == "pledge_pct")
        .order_by(m.MetricValue.period_end.desc()).limit(1)
    ).scalar()
    rpt = session.execute(
        select(m.MetricValue.value).where(m.MetricValue.company_id == company.id, m.MetricValue.metric.in_(RPT_METRICS))
        .order_by(m.MetricValue.period_end.desc()).limit(1)
    ).scalar()
    fines = session.execute(
        select(func.count()).select_from(m.RegulatoryAction).where(
            m.RegulatoryAction.company_id == company.id, m.RegulatoryAction.action_type == "fine",
            m.RegulatoryAction.match_status == "confirmed", m.RegulatoryAction.order_date >= add_months(as_of, -36))
    ).scalar()
    links = ps["regulatory_links"]
    g = GovernanceInputs(
        directors=board["directors"], independent=board["independent"], chair=board["chair"], women=board["women"],
        pay_pct_pat=pvp.get("kmp_pay_pct_pat"), pay_with_loss=pvp.get("note") == "pay with a loss",
        auditor_resigned_with_concerns=any(a["with_concerns"] for a in res["auditor_resignations"]) if have_events else None,
        auditor_resignations=len(res["auditor_resignations"]) if have_events else None,
        auditor_changes=res["auditor_changes"] if have_events else None,
        rpt_pct_revenue=rpt, pledge_pct=pledge, fines=int(fines or 0),
        id_resignations=len(res["independent_director_resignations"]) if have_events else None,
        cfo_changes=res["cfo_changes"] if have_events else None, cs_changes=res["cs_changes"] if have_events else None,
        person_actions_confirmed=sum(lk["match_status"] == "confirmed" for lk in links) if people else None,
        person_actions_review=sum(lk["match_status"] == "needs_review" for lk in links) if people else None,
        distressed_directorships=len(ps["distressed_directorships"]) if people else None,
    )
    return g, {"people": ps, "pay": pvp or None}


def compute(session: Session, company: m.Company, fd: FinData | None, as_of: date, period_end: date,
            basis: str) -> MetricRecord:
    g, extra = load_inputs(session, company, fd, as_of)
    return governance_metric(company.isin, g, period_end, basis, extra)
