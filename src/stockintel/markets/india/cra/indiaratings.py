"""India Ratings and Research (Ind-Ra): public JSON used by its Angular site (no login).

* ``/home/GetSearch?searchKey=<name>`` -> issuerList [{issuerID, name}]
* ``/home/GetIssuerDetails?issuerId=<id>&noOfShowEntry=10`` -> current ratings per instrument
"""

from __future__ import annotations

from datetime import date
from typing import Any

from stockintel.core.contracts import RatingActionRecord
from stockintel.markets.india.cra.base import RatingAgencyAdapter, parse_date, to_decimal
from stockintel.markets.india.cra.icra import search_keyword
from stockintel.markets.india.cra.parse import parse_rating_text

BASE = "https://www.indiaratings.co.in"
HEADERS = {"Accept": "application/json, text/plain, */*", "Referer": BASE + "/"}


def parse_issuer_details(data: list[dict[str, Any]], issuer_id: str, as_of: date) -> list[RatingActionRecord]:
    out = []
    for issuer in data or []:
        name = issuer.get("name") or issuer.get("issuerName") or ""
        d = parse_date(issuer.get("effectiveDate")) or as_of
        for r in issuer.get("ratingsList") or []:
            amount = to_decimal(r.get("amount")) if str(r.get("currency", "INR")).upper() == "INR" else None
            text = r.get("rating") or ""
            parsed = parse_rating_text(text)
            if r.get("outlook") and not parsed.outlook:
                parsed.outlook = str(r["outlook"]).capitalize()
            inst = r.get("instrumentName")
            out.append(
                RatingActionRecord(
                    company_name=name, agency="India Ratings", instrument=inst,
                    amount_cr=None if amount is None else amount / 10,  # the site gives INR million
                    rating=parsed.rating or (text or None), outlook=parsed.outlook, watch=parsed.watch,
                    action="other", action_date=d,
                    issuer_not_cooperating=parsed.issuer_not_cooperating or bool(r.get("isNCOStatus")),
                    rationale_url=f"{BASE}/issuer-details/{issuer_id}",
                    source_ref=f"indra:{issuer_id}:{inst}:{parsed.rating or text}",
                )
            )
    return out


class IndiaRatingsAdapter(RatingAgencyAdapter):
    agency = "India Ratings"
    source = "cra_indiaratings"

    def search_issuers(self, keyword: str) -> list[dict[str, Any]]:
        data = self.http.get_json("/home/GetSearch", params={"searchKey": keyword}, headers=HEADERS)
        return list((data or {}).get("issuerList") or [])

    def company_actions(self, company_name: str, *, accept=None) -> list[RatingActionRecord]:
        """``accept(name) -> bool`` limits detail requests to issuers that look like the company."""
        out: list[RatingActionRecord] = []
        for issuer in self.search_issuers(search_keyword(company_name))[:5]:
            if accept is not None and not accept(issuer.get("name", "")):
                continue
            iid = str(issuer.get("issuerID"))
            data = self.http.get_json("/home/GetIssuerDetails", params={"issuerId": iid, "noOfShowEntry": 10},
                                      headers=HEADERS)
            recs = parse_issuer_details(data, iid, date.today())
            for r in recs:
                r.company_name = r.company_name or issuer.get("name", "")
            out.extend(recs)
        return out
