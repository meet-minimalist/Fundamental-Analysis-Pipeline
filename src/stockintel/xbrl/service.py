"""Parse an XBRL file and save its records with ``stockintel.core.repository``.

``parse_and_save(source, isin, source_url)`` detects the document kind (results,
shareholding pattern, governance), parses it and saves:

* results       -> ``financial_fact`` (repository.save_financial_facts); the detected template
  is written to ``company.accounting_template`` when the company still has the default.
* shareholding  -> ``shareholding`` + ``pledge_snapshot``
* governance    -> parsed only (no repository function for people / roles yet; see the
  shared-file request in the work-package report). The records are returned.

Order matters for revised filings: process filings in broadcast order, so the latest
revision overwrites earlier values (all saves are upserts).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from stockintel.core import repository as repo
from stockintel.core.contracts import AccountingTemplate, CompanyRoleRecord
from stockintel.core.db import session_scope
from stockintel.core.logging import get_logger
from stockintel.xbrl.governance import parse_governance
from stockintel.xbrl.parser import Source, _read_bytes, parse_results
from stockintel.xbrl.shareholding import parse_shareholding

log = get_logger(__name__)

RESULTS, SHAREHOLDING, GOVERNANCE = "results", "shareholding", "governance"


@dataclass
class SaveSummary:
    kind: str
    isin: str | None
    saved: int = 0
    facts: int = 0
    template: str | None = None
    periods: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    roles: list[CompanyRoleRecord] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "isin": self.isin, "saved": self.saved, "facts": self.facts,
                "template": self.template, "periods": self.periods, "warnings": len(self.warnings)}


def detect_kind(data: bytes) -> str:
    if b"CategoryOfShareholdersAxis" in data:
        return SHAREHOLDING
    if b"CompositionOfBoardOfDirectorsAxis" in data or b"GOVERNANCE" in data[:3000].upper():
        return GOVERNANCE
    return RESULTS


def parse_and_save(
    source: Source,
    isin: str | None = None,
    source_url: str | None = None,
    *,
    kind: str = "auto",
    session: Session | None = None,
    save: bool = True,
) -> SaveSummary:
    """Parse ``source`` (path or bytes) and save the records. Returns a summary."""
    data, _ = _read_bytes(source) if not isinstance(source, bytes) else (source, None)
    the_kind = detect_kind(data) if kind == "auto" else kind
    if session is None and save:
        with session_scope() as s:
            return _run(data, the_kind, isin, source_url, s, save)
    return _run(data, the_kind, isin, source_url, session, save)


def _run(data: bytes, kind: str, isin: str | None, url: str | None, s: Session | None, save: bool) -> SaveSummary:
    if kind == SHAREHOLDING:
        shp = parse_shareholding(data, isin=isin, source_url=url)
        out = SaveSummary(kind, shp.isin, facts=len(shp.records), periods=[str(shp.period_end)], warnings=shp.warnings)
        if save and s is not None:
            out.saved = repo.save_shareholding(s, shp.records)
            if shp.pledge is not None:
                repo.save_pledges(s, [shp.pledge])
        return out
    if kind == GOVERNANCE:
        roles = parse_governance(data, isin=isin, source_url=url)
        out = SaveSummary(kind, roles[0].isin if roles else isin, facts=len(roles), roles=roles)
        if save and s is not None:
            out.saved = repo.save_company_roles(s, roles)
        return out
    res = parse_results(data, isin=isin, source_url=url)
    out = SaveSummary(kind, res.isin, facts=len(res.facts), template=res.template,
                      periods=[f"{pt} {pe}" for pe, pt in res.periods], warnings=res.warnings)
    if save and s is not None:
        out.saved = repo.save_financial_facts(s, res.facts)
        if out.saved and res.template != AccountingTemplate.CORPORATE.value:
            repo.set_accounting_template(s, res.isin, res.template)
    return out


def parse_and_save_many(paths: list[Path], isin: str | None = None) -> list[SaveSummary]:
    return [parse_and_save(p, isin) for p in paths]
