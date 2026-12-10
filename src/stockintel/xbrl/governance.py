"""Corporate-governance XBRL (Integrated Filing - Governance, Reg. 27) -> board composition.

Each director is one member of the typed ``CompositionOfBoardOfDirectorsAxis``. We read name,
DIN, positions, appointment / cessation dates and directorship counts, and return one
``CompanyRoleRecord`` per role:

* ``PositionOfDirectorInBoardOne``: "Executive Director" -> role ``director`` (category
  ``executive``); "Non-Executive - Independent Director" -> ``independent_director``;
  "Non-Executive - Non Independent Director" -> ``director`` (``non_executive``).
* Positions Two / Three add extra roles: "Chairperson..." -> ``chairman``; "MD" -> ``md``;
  "CEO" -> ``ceo``.

PAN (masked in the file) is never read. Of the date of birth only the year is kept.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from stockintel.core.contracts import CompanyRoleRecord, PersonRecord
from stockintel.xbrl.parser import Source, XbrlParseError, _parse_date, parse_instance

BOARD_AXIS = "CompositionOfBoardOfDirectorsAxis"


def _primary_role(position: str) -> tuple[str, str]:
    low = position.lower()
    if "independent" in low and "non independent" not in low and "non-independent" not in low:
        return "independent_director", "non_executive_independent"
    if low.startswith("executive"):
        return "director", "executive"
    if "non-executive" in low or "non executive" in low:
        return "director", "non_executive"
    return "director", position[:48] or "unknown"


def _extra_roles(position: str) -> list[str]:
    low = position.lower()
    roles = []
    if "chairperson" in low or "chairman" in low:
        roles.append("chairman")
    if "md" in low.replace("-", " ").split() or "managing director" in low:
        roles.append("md")
    if "ceo" in low:
        roles.append("ceo")
    return roles


def parse_governance(source: Source, *, isin: str | None = None, source_url: str | None = None) -> list[CompanyRoleRecord]:
    """Board composition from a governance XBRL file. Empty list when the file has none."""
    inst = parse_instance(source)
    the_isin = (isin or inst.text("ISIN") or "").strip().upper()
    if not the_isin:
        raise XbrlParseError("No ISIN in the governance file; pass isin=...")
    by_member: dict[str, dict[str, str]] = defaultdict(dict)
    for f in inst.facts:
        ctx = inst.contexts.get(f.context_id)
        if ctx is None or len(ctx.dims) != 1 or ctx.dims[0][0] != BOARD_AXIS or not f.text:
            continue
        by_member[ctx.dims[0][1]].setdefault(f.concept, f.text)
    out: list[CompanyRoleRecord] = []
    for _, d in sorted(by_member.items()):
        name = (d.get("NameOftheDirector") or d.get("NameOfTheDirector") or "").strip()
        if not name:
            continue
        din = (d.get("DirectorIdentificationNumberOfDirector") or "").strip()
        din = din if din.isdigit() and len(din) <= 8 else None
        dob = _parse_date(d.get("DateOfBirth"))
        profile: dict[str, Any] = {
            "title": d.get("Title"),
            "birth_year": dob.year if dob else None,
            "status": d.get("CurrentStatusDirector"),
            "tenure_months": d.get("TenureOfDirector"),
            "directorships_listed": d.get("NumberOfDirectorshipInListedEntitiesIncludingThisListedEntity"),
            "independent_directorships_listed": d.get(
                "NumberOfIndependentDirectorshipInListedEntitiesIncludingThisListedEntity"),
            "reappointed_on": d.get("DateOfReappointmentOfDirector"),
            "source": "governance_xbrl",
        }
        profile = {k: v for k, v in profile.items() if v is not None}
        person = PersonRecord(name=name, din=din, profile=profile)
        start = _parse_date(d.get("DateOfAppointmentOfDirector"))
        end = _parse_date(d.get("DateOfCessationOfDirector") or d.get("DateOfCessation"))
        status = (d.get("CurrentStatusDirector") or "").lower()
        end_reason = None if not end and status in ("", "active") else (d.get("CurrentStatusDirector") or None)
        pos1 = d.get("PositionOfDirectorInBoardOne", "")
        role, category = _primary_role(pos1)
        roles = [(role, category)]
        for key in ("PositionOfDirectorInBoardTwo", "PositionOfDirectorInBoardThree"):
            pos = d.get(key, "")
            if pos and pos.lower() != "not applicable":
                roles += [(r, pos[:48]) for r in _extra_roles(pos)]
        for r, cat in roles:
            out.append(CompanyRoleRecord(isin=the_isin, person=person, role=r, category=cat, start_date=start,
                                         end_date=end, end_reason=end_reason, source_url=source_url))
    return out
