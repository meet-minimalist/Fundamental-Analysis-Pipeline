"""Key people (module 6): save directors / KMP and compute people red-flag inputs. No LLM here.

* ``roles_from_facts`` -> ``CompanyRoleRecord`` list from ``director_profile`` / ``director_din``
  facts (``extract.director_profiles``); ``save_people`` writes them with
  ``repository.save_company_roles`` (profile JSON on ``person``).
* ``regulatory_links``: SEBI / IBBI / MCA actions linked to a person of the company: a direct
  ``regulatory_action.person_id`` link, or a person-name match (``entity_match`` normalisation,
  score >= ``PERSON_NAME_MIN``) against the entities of the action. Name + DIN in the action
  text -> ``confirmed``; name only -> ``needs_review`` (two identifiers rule of the plan).
* ``distressed_directorships``: other directorships of a person (profile) in companies that are
  under insolvency (IBBI rows of ``regulatory_action``) or not active in the ``company`` table
  (struck off, liquidated ...).
* ``resignations``: announcements with tags ``independent_director_resignation``, ``cfo_change``,
  ``cs_change``, ``auditor_resignation`` (reason from ``exchange_actions.parse_auditor_resignation``);
  CFO / CS churn = number of change events in 3 years (events within ``CHURN_MERGE_DAYS`` days are one
  change: a resignation and the appointment of the successor).
* ``pay_vs_profit``: remuneration of executive directors / KMP (``remuneration`` facts) as % of PAT.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core import repository as repo
from stockintel.core.contracts import CompanyRoleRecord, ExtractedFactRecord, MatchStatus, PersonRecord
from stockintel.core.periods import add_months
from stockintel.markets.india.entity_match import name_score, normalize_company_name, normalize_person_name
from stockintel.markets.india.exchange_actions import parse_auditor_resignation

PERSON_NAME_MIN = 92.0
COMPANY_NAME_MIN = 93.0
CHURN_MERGE_DAYS = 45
PEOPLE_TAGS = ("independent_director_resignation", "director_resignation", "cfo_change", "cs_change",
               "auditor_resignation", "auditor_change")
PROFILE_KEYS = ("qualifications", "experience_years", "experience_text", "age", "appointment_date",
                "other_directorships", "gender", "category", "role")


def announcement_filter(session: Session, company_id: int):
    """Announcements of a company: linked by ``company_id``, or not linked but with one of its symbols.

    Some exchange rows carry an old ISIN (for example after a share split), so they have no
    ``company_id``; the symbol still identifies the company.
    """
    symbols = session.execute(
        select(m.Listing.exchange, m.Listing.symbol).where(m.Listing.company_id == company_id)
    ).all()
    unlinked = [and_(m.Announcement.company_id.is_(None), m.Announcement.exchange == ex, m.Announcement.symbol == sym)
                for ex, sym in symbols]
    return or_(m.Announcement.company_id == company_id, *unlinked)


# --------------------------------------------------------------------------- facts -> roles


def roles_from_facts(isin: str, facts: Iterable[ExtractedFactRecord | dict[str, Any]],
                     source_url: str | None = None) -> list[CompanyRoleRecord]:
    """One role record per (person, role). LLM profiles win over DIN-scan facts of the same DIN/name."""
    best: dict[str, dict[str, Any]] = {}
    for f in facts:
        key, value, validated = (f.key, f.value, f.validated) if hasattr(f, "key") else (
            f["key"], f["value"], f.get("validated", True))
        if not validated or key not in ("director_profile", "director_din"):
            continue
        name = str(value.get("name") or "").strip()
        if not name:
            continue
        ident = value.get("din") or normalize_person_name(name)
        old = best.get(ident)
        if old is None or (old.get("_key") == "director_din" and key == "director_profile"):
            best[ident] = {**value, "_key": key}
        else:  # merge missing fields
            for k, v in value.items():
                old.setdefault(k, v)
    out: list[CompanyRoleRecord] = []
    for v in best.values():
        profile = {k: v[k] for k in PROFILE_KEYS if v.get(k) not in (None, "", [])}
        profile["source"] = "annual_report" if v["_key"] == "director_profile" else "din_scan"
        roles = v.get("roles") or v.get("roles_hint") or ["director"]
        start = None
        if v.get("appointment_date"):
            try:
                start = date.fromisoformat(v["appointment_date"])
            except ValueError:
                start = None
        person = PersonRecord(name=v["name"][:255], din=v.get("din"), profile=profile)
        for role in roles:
            out.append(CompanyRoleRecord(isin=isin, person=person, role=role, category=v.get("category"),
                                         start_date=start, source_url=source_url))
    return out


def save_people(session: Session, isin: str, facts: Iterable[ExtractedFactRecord], source_url: str | None = None) -> int:
    records = roles_from_facts(isin, facts, source_url)
    return repo.save_company_roles(session, records) if records else 0


# --------------------------------------------------------------------------- people of a company


@dataclass
class PersonInfo:
    person_id: int
    name: str
    din: str | None
    roles: set[str]
    profile: dict[str, Any] = field(default_factory=dict)
    current: bool = True


def company_people(session: Session, company_id: int) -> list[PersonInfo]:
    rows = session.execute(
        select(m.Person, m.CompanyRole.role, m.CompanyRole.end_date)
        .join(m.CompanyRole, m.CompanyRole.person_id == m.Person.id)
        .where(m.CompanyRole.company_id == company_id)
    ).all()
    by: dict[int, PersonInfo] = {}
    for person, role, end in rows:
        info = by.setdefault(person.id, PersonInfo(person.id, person.name, person.din, set(), dict(person.profile or {})))
        if end is None or end >= date.today():
            info.roles.add(role)
    for info in by.values():
        info.current = bool(info.roles)
    return list(by.values())


# --------------------------------------------------------------------------- regulatory links


@dataclass
class ActionRow:
    id: int
    regulator: str
    action_type: str
    title: str
    order_date: date | None
    entities: list[str]
    person_id: int | None = None
    company_id: int | None = None
    match_status: str | None = None


def regulatory_links(people: Sequence[PersonInfo], actions: Sequence[ActionRow]) -> list[dict[str, Any]]:
    """Actions that name a person of the company (see module docstring)."""
    out = []
    for p in people:
        norm = normalize_person_name(p.name)
        if len(norm.split()) < 2:
            continue  # a one-word name is too weak to match
        for a in actions:
            if a.person_id == p.person_id:
                out.append(_link(p, a, MatchStatus.CONFIRMED.value, 100.0, "person_id"))
                continue
            best = max((name_score(norm, normalize_person_name(e)) for e in a.entities if e), default=0.0)
            if best < PERSON_NAME_MIN:
                continue
            din_hit = bool(p.din) and (p.din in a.title or any(p.din in e for e in a.entities))
            out.append(_link(p, a, MatchStatus.CONFIRMED.value if din_hit else MatchStatus.NEEDS_REVIEW.value, best,
                             "name + DIN" if din_hit else "name only"))
    return out


def _link(p: PersonInfo, a: ActionRow, status: str, score: float, how: str) -> dict[str, Any]:
    return {"person": p.name, "din": p.din, "action_id": a.id, "regulator": a.regulator, "action_type": a.action_type,
            "title": a.title[:300], "order_date": a.order_date.isoformat() if a.order_date else None,
            "match_status": status, "score": round(score, 1), "how": how}


def load_person_actions(session: Session) -> list[ActionRow]:
    rows = session.execute(
        select(m.RegulatoryAction).where(m.RegulatoryAction.regulator.in_(["SEBI", "IBBI", "MCA", "RBI"]))
    ).scalars()
    return [ActionRow(r.id, r.regulator, r.action_type, r.title or "", r.order_date, [str(e) for e in r.entities or []],
                      r.person_id, r.company_id, r.match_status) for r in rows]


# --------------------------------------------------------------------------- distressed directorships


def distressed_directorships(people: Sequence[PersonInfo], insolvent_names: Iterable[str],
                             inactive_names: Iterable[str]) -> list[dict[str, Any]]:
    """Other directorships in insolvent / inactive companies (names compared after normalisation)."""
    insolvent = {normalize_company_name(n) for n in insolvent_names if n}
    inactive = {normalize_company_name(n) for n in inactive_names if n}
    out = []
    for p in people:
        for comp in p.profile.get("other_directorships") or []:
            norm = normalize_company_name(str(comp))
            if not norm:
                continue
            for kind, pool in (("insolvency", insolvent), ("inactive", inactive)):
                hit = norm if norm in pool else next((n for n in pool if name_score(norm, n) >= COMPANY_NAME_MIN), None)
                if hit:
                    out.append({"person": p.name, "din": p.din, "company": comp, "status": kind})
                    break
    return out


def load_distressed_names(session: Session) -> tuple[list[str], list[str]]:
    insolvent: list[str] = []
    for entities, title in session.execute(
        select(m.RegulatoryAction.entities, m.RegulatoryAction.title).where(m.RegulatoryAction.regulator == "IBBI")
    ):
        insolvent += [str(e) for e in entities or []] or [title]
    inactive = list(session.scalars(select(m.Company.name).where(m.Company.status != "active")))
    return insolvent, inactive


# --------------------------------------------------------------------------- resignations, churn


@dataclass
class PeopleEvent:
    on: date
    tags: list[str]
    text: str


def merge_changes(days: Sequence[date], window: int = CHURN_MERGE_DAYS) -> int:
    """Number of changes: events closer than ``window`` days to the previous one are the same change."""
    count, last = 0, None
    for d in sorted(days):
        if last is None or (d - last).days > window:
            count += 1
        last = d
    return count


def resignation_summary(events: Sequence[PeopleEvent], as_of: date, years: int = 3) -> dict[str, Any]:
    since = add_months(as_of, -12 * years)
    recent = [e for e in events if since <= e.on <= as_of]
    auditor = []
    for e in recent:
        if "auditor_resignation" in e.tags:
            res = parse_auditor_resignation(e.text)
            auditor.append({"date": e.on.isoformat(), "concerns": res.concerns, "benign_reason": res.benign_reason,
                            "states_no_concern": res.states_no_concern, "with_concerns": res.with_concerns,
                            "text": e.text[:300]})
    return {
        "years": years,
        "independent_director_resignations": [
            {"date": e.on.isoformat(), "text": e.text[:300]} for e in recent if "independent_director_resignation" in e.tags
        ],
        "director_resignations": sum("director_resignation" in e.tags for e in recent),
        "cfo_changes": merge_changes([e.on for e in recent if "cfo_change" in e.tags]),
        "cs_changes": merge_changes([e.on for e in recent if "cs_change" in e.tags]),
        "auditor_resignations": auditor,
        "auditor_changes": merge_changes([e.on for e in recent if "auditor_change" in e.tags]),
        "events_seen": len(recent),
    }


def load_people_events(session: Session, company_id: int) -> tuple[list[PeopleEvent], date | None]:
    """People events from announcements, plus the date of the oldest announcement (data window)."""
    rows = session.execute(
        select(m.Announcement.announced_at, m.Announcement.classified_tags, m.Announcement.subject,
               m.Announcement.body, m.Announcement.category)
        .where(announcement_filter(session, company_id))
    ).all()
    out, oldest = [], None
    for at, tags, subject, body, category in rows:
        d = at.date() if isinstance(at, datetime) else at
        oldest = d if oldest is None or d < oldest else oldest
        hit = [t for t in (tags or []) if t in PEOPLE_TAGS]
        if hit:
            out.append(PeopleEvent(d, hit, " ".join(x for x in (category, subject, body) if x)))
    return out, oldest


# --------------------------------------------------------------------------- pay vs profit


def _same_person(a: str, b: str) -> bool:
    """'P. Srinivas Reddy' = 'Srinivas Reddy P' = 'Parvat Srinivas Reddy'; 'A. Shah' is not 'B. Shah'."""
    ta, tb = (re.findall(r"[a-z]+", normalize_person_name(x).lower()) for x in (a, b))
    wa, wb = ({t for t in ts if len(t) > 1} for ts in (ta, tb))
    if not wa or not wb:
        return ta == tb
    if not (wa <= wb or wb <= wa):
        return False
    ra, rb = [t for t in ta if t not in wb], [t for t in tb if t not in wa]  # initials and additional words
    if not ra or not rb:
        return True
    return {t[0] for t in ra} <= {t[0] for t in rb} or {t[0] for t in rb} <= {t[0] for t in ra}


def pay_per_person(pay_facts: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per person. A report shows the same pay in several tables (corporate governance, Rule 5, MGT-7).

    Amounts that differ by less than 3 % (rounding) are one amount. The amount that most tables show is used;
    with an equal count, the larger one (a smaller one is usually only a part, such as the salary)."""
    people: list[list[dict[str, Any]]] = []
    for v in sorted(pay_facts, key=lambda v: -len(v.get("name") or "")):
        group = next((g for g in people if _same_person(g[0].get("name") or "", v.get("name") or "")), None)
        if group is None:
            people.append([v])
        else:
            group.append(v)
    out = []
    for g in people:
        amounts = [float(v["amount_inr"]) for v in g if v.get("amount_inr")]
        best = max(amounts, key=lambda a: (sum(abs(a - b) <= 0.03 * a for b in amounts), a), default=None)
        out.append({**g[0], "amount_inr": best, "is_promoter": any(v.get("is_promoter") for v in g)})
    return out


def pay_vs_profit(pay_facts: Sequence[dict[str, Any]], pat_inr: float | None) -> dict[str, Any]:
    """Executive / KMP pay as % of PAT (``pay_facts``: values of ``kmp_remuneration`` facts)."""
    pay_facts = pay_per_person(pay_facts)
    total = sum(float(v["amount_inr"]) for v in pay_facts if v.get("amount_inr"))
    promoter = sum(float(v["amount_inr"]) for v in pay_facts if v.get("amount_inr") and v.get("is_promoter"))
    out: dict[str, Any] = {"kmp_pay_inr": total or None, "promoter_pay_inr": promoter or None, "pat_inr": pat_inr,
                           "people": len(pay_facts)}
    if total and pat_inr and pat_inr > 0:
        out["kmp_pay_pct_pat"] = round(100.0 * total / pat_inr, 3)
        out["promoter_pay_pct_pat"] = round(100.0 * promoter / pat_inr, 3) if promoter else None
    elif total and pat_inr is not None and pat_inr <= 0:
        out["note"] = "pay with a loss"
    return out


def load_pay_facts(session: Session, company_id: int) -> tuple[list[dict[str, Any]], date | None]:
    """Remuneration facts of the latest annual report that has them."""
    rows = session.execute(
        select(m.ExtractedFact.value, m.ExtractedFact.period_end, m.ExtractedFact.document_id)
        .where(m.ExtractedFact.company_id == company_id, m.ExtractedFact.module == "remuneration",
               m.ExtractedFact.validated)
    ).all()
    if not rows:
        return [], None
    latest = max((r[1] for r in rows if r[1]), default=None)
    return [dict(r[0]) for r in rows if r[1] == latest], latest


# --------------------------------------------------------------------------- summary


def people_summary(session: Session, company: m.Company, as_of: date) -> dict[str, Any]:
    """All people red-flag inputs of one company (stored in the governance metric meta)."""
    people = company_people(session, company.id)
    links = regulatory_links(people, load_person_actions(session))
    insolvent, inactive = load_distressed_names(session)
    distressed = distressed_directorships(people, insolvent, inactive)
    events, oldest = load_people_events(session, company.id)
    res = resignation_summary(events, as_of)
    res["data_since"] = oldest.isoformat() if oldest else None
    return {
        "people": len(people),
        "with_din": sum(1 for p in people if p.din),
        "regulatory_links": links,
        "distressed_directorships": distressed,
        "resignations": res,
    }
