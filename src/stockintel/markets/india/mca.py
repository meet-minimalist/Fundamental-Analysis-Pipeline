"""MCA (Ministry of Corporate Affairs) data.

Status (checked 2026-12-10): the MCA21 V3 "Master Data" service (company / director master data)
shows a CAPTCHA, and director/company detail pages need it too. We do not bypass captchas, so
nothing is fetched from mca.gov.in. The disqualified-director lists are not published as open files
on the V3 site.

Instead this module defines the records and a manual CSV import, so a person can download data
by hand (or get it from a licensed source) and load it:

company CSV columns:  cin, company_name, status, date_of_incorporation, roc, listed (Y/N), email(ignored)
director CSV columns: din, director_name, cin, company_name, designation, appointment_date, cessation_date,
                      disqualified (Y/N), disqualified_reason
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

CAPTCHA_GAP = "MCA21 V3 master data needs a CAPTCHA; not collected automatically (manual CSV import only)."


@dataclass
class McaCompany:
    cin: str
    name: str
    status: str | None = None  # Active | Strike Off | Under Liquidation | Dormant | Amalgamated ...
    incorporated_on: date | None = None
    roc: str | None = None
    listed: bool | None = None


@dataclass
class McaDirector:
    din: str
    name: str
    cin: str | None = None
    company_name: str | None = None
    designation: str | None = None
    appointed_on: date | None = None
    ceased_on: date | None = None
    disqualified: bool = False
    disqualified_reason: str | None = None


def _d(s: str | None) -> date | None:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _yes(s: str | None) -> bool:
    return (s or "").strip().lower() in {"y", "yes", "true", "1"}


def _rows(src: str | Path) -> list[dict[str, str]]:
    text = Path(src).read_text(encoding="utf-8-sig") if isinstance(src, Path) or "\n" not in str(src) else str(src)
    return [{(k or "").strip().lower(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(text))]


def read_company_csv(src: str | Path) -> list[McaCompany]:
    out = []
    for r in _rows(src):
        if not r.get("cin"):
            continue
        out.append(McaCompany(r["cin"].upper(), r.get("company_name", ""), r.get("status") or None,
                              _d(r.get("date_of_incorporation")), r.get("roc") or None,
                              _yes(r.get("listed")) if r.get("listed") else None))
    return out


def read_director_csv(src: str | Path) -> list[McaDirector]:
    out = []
    for r in _rows(src):
        if not r.get("din"):
            continue
        out.append(McaDirector(r["din"].zfill(8), r.get("director_name", ""), (r.get("cin") or "").upper() or None,
                               r.get("company_name") or None, r.get("designation") or None,
                               _d(r.get("appointment_date")), _d(r.get("cessation_date")),
                               _yes(r.get("disqualified")), r.get("disqualified_reason") or None))
    return out
