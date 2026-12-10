"""CARE Ratings (CareEdge): public JSON behind the "Find ratings" page.

* ``/api/content/rating-list?search=<name>&page=1&limit=20`` -> current rating per company
* ``/api/content/company/listing?search=<name>&page=1&limit=8`` -> latest press-release PDF
"""

from __future__ import annotations

from typing import Any

from stockintel.core.contracts import RatingActionRecord
from stockintel.markets.india.cra.base import RatingAgencyAdapter, parse_date
from stockintel.markets.india.cra.icra import search_keyword
from stockintel.markets.india.cra.parse import parse_rating_text

BASE = "https://www.careratings.com"


def parse_rating_list(data: dict[str, Any], pr_urls: dict[str, str] | None = None) -> list[RatingActionRecord]:
    out = []
    for item in data.get("items") or []:
        d = parse_date(item.get("rr_pr_published_date"))
        if not d:
            continue
        text = item.get("rating") or item.get("rating_title") or ""
        parsed = parse_rating_text(text)
        cid = item.get("company_display_id") or item.get("company_name")
        out.append(
            RatingActionRecord(
                company_name=item.get("company_name") or "", agency="CARE",
                rating=parsed.rating or (text or None), outlook=parsed.outlook, watch=parsed.watch,
                action="other",  # current rating, not a dated action
                action_date=d, issuer_not_cooperating=parsed.issuer_not_cooperating,
                rationale_url=(pr_urls or {}).get(cid),
                source_ref=f"care:{cid}:{d.isoformat()}:{parsed.rating or text}",
            )
        )
    return out


def pr_url_map(data: dict[str, Any]) -> dict[str, str]:
    out = {}
    for item in data.get("items") or []:
        url = item.get("latestPrPdfUrl")
        if url and item.get("companyDisplayId"):
            out[item["companyDisplayId"]] = url if url.startswith("http") else BASE + url
    return out


class CareAdapter(RatingAgencyAdapter):
    agency = "CARE"
    source = "cra_care"

    def company_actions(self, company_name: str) -> list[RatingActionRecord]:
        kw = search_keyword(company_name)
        hdr = {"Accept": "application/json", "Referer": BASE + "/find-ratings"}
        data = self.http.get_json("/api/content/rating-list", params={"search": kw, "page": "1", "limit": "20"},
                                  headers=hdr)
        if not data.get("items"):
            return []
        listing = self.http.get_json("/api/content/company/listing", params={"search": kw, "page": "1", "limit": "8"},
                                     headers=hdr)
        return parse_rating_list(data, pr_url_map(listing))
