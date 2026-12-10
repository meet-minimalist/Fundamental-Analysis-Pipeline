"""CRISIL Ratings: public rating-rationale listing (JSON) and rationale pages (HTML).

Listing: ``/content/crisilratings/en/home/our-business/ratings/rating-rationale/_jcr_content/
wrapper_100_par/ratingresultlisting.results.json?cmd=RR&start=0&limit=100&filters={...}``
(filter key ``company_name`` needs the exact name as CRISIL writes it, e.g. "Gabriel India Limited").
Rationale: ``/mnt/winshare/Ratings/RatingList/RatingDocs/<ratingFileName>``.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from bs4 import BeautifulSoup

from stockintel.core.contracts import RatingActionRecord
from stockintel.core.http import HttpError
from stockintel.core.logging import get_logger
from stockintel.markets.india.cra.base import RatingAgencyAdapter, parse_date, split_title, to_decimal
from stockintel.markets.india.cra.parse import parse_rating_text

LISTING = (
    "/content/crisilratings/en/home/our-business/ratings/rating-rationale/_jcr_content/"
    "wrapper_100_par/ratingresultlisting.results.json"
)
log = get_logger(__name__)
DOC_BASE = "https://www.crisilratings.com/mnt/winshare/Ratings/RatingList/RatingDocs/"


def name_variants(name: str) -> list[str]:
    """CRISIL writes "Limited"; our table often has "Ltd."."""
    base = re.sub(r"\s+", " ", name).strip()
    full = re.sub(r"\bLtd\.?$", "Limited", base, flags=re.I)
    full = re.sub(r"\bCo\.\s", "Company ", full)
    out = [full, base]
    if full.lower().startswith("the "):
        out.append(full[4:])
    return list(dict.fromkeys(out))


def parse_listing(data: dict[str, Any], agency: str = "CRISIL") -> list[RatingActionRecord]:
    out = []
    for doc in data.get("docs") or []:
        heading = doc.get("heading") or ""
        name = doc.get("companyName") or split_title(heading)[0]
        _, action_text = split_title(heading)
        parsed = parse_rating_text(action_text or heading)
        d = parse_date(doc.get("ratingDate") or doc.get("transDate"))
        if not d:
            continue
        fname = doc.get("ratingFileName")
        out.append(
            RatingActionRecord(
                company_name=name, agency=agency, rating=parsed.rating, outlook=parsed.outlook,
                watch=parsed.watch, action=parsed.action, action_date=d,
                issuer_not_cooperating=parsed.issuer_not_cooperating,
                rationale_url=(DOC_BASE + fname) if fname else None,
                source_ref=f"crisil:{doc.get('prId') or fname}",
            )
        )
    return out


def parse_rationale(html: bytes | str) -> dict[str, Any]:
    """Rating table of a CRISIL rationale page: total amount, long and short term ratings."""
    soup = BeautifulSoup(html, "lxml")
    text = soup.get_text("\n", strip=True)
    out: dict[str, Any] = {}
    m = re.search(r"Total Bank Loan Facilities Rated\s*Rs\.?\s*([\d,.]+)\s*Crore", text, re.I)
    if m:
        out["amount_cr"] = to_decimal(m.group(1))
    for label, key in (("Long Term Rating", "long"), ("Short Term Rating", "short")):
        m = re.search(label + r"\s*\n(.{0,120})", text)
        if m:
            out[key] = parse_rating_text(m.group(1).replace("\n", " "))
    return out


class CrisilAdapter(RatingAgencyAdapter):
    agency = "CRISIL"
    source = "cra_crisil"

    def _listing(self, start: int, limit: int, filters: dict[str, str]) -> dict[str, Any]:
        params = {"cmd": "RR", "start": start, "limit": limit, "filters": json.dumps(filters)}
        return self.http.get_json(LISTING, params=params)

    def recent_actions(self, since: date, *, page_size: int = 100, max_pages: int = 20) -> list[RatingActionRecord]:
        """All rating actions (any company) published on or after ``since`` (newest first)."""
        out: list[RatingActionRecord] = []
        for page in range(max_pages):
            recs = parse_listing(self._listing(page * page_size, page_size, {}))
            if not recs:
                break
            out.extend(r for r in recs if r.action_date >= since)
            if min(r.action_date for r in recs) < since:
                break
        return out

    def company_actions(self, company_name: str, *, with_details: bool = True) -> list[RatingActionRecord]:
        for variant in name_variants(company_name):
            try:
                recs = parse_listing(self._listing(0, 50, {"company_name": variant}))
            except HttpError as exc:  # the listing sometimes answers with an HTML page (no result)
                if exc.status_code and exc.status_code >= 400:
                    raise
                log.info("CRISIL: no JSON for %r", variant)
                continue
            if recs:
                if with_details:
                    self._fill_details(recs[:1])
                return recs
        return []

    def _fill_details(self, recs: list[RatingActionRecord]) -> None:
        """Fetch the rationale page of records without a rating symbol (or without amount)."""
        for r in recs:
            if not r.rationale_url:
                continue
            info = parse_rationale(self.http.get_bytes(r.rationale_url))
            long_, short = info.get("long"), info.get("short")
            main = long_ if long_ and long_.rating else short
            if main and main.rating and not r.rating:
                r.rating, r.outlook = main.rating, main.outlook or r.outlook
            r.amount_cr = info.get("amount_cr") or r.amount_cr
