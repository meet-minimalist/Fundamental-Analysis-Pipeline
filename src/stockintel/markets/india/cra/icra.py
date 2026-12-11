"""ICRA: rationale search page (server-rendered HTML) and rationale PDFs.

Search: ``/Rating/AllRatingRationales?Keyword=<name>`` -> tables of (date, sector, "Company: action", link).
PDF: ``/Rating/ShowRationalReportFilePdfViewer/<Id>`` -> "Summary of rating action" table.
"""

from __future__ import annotations

import re

import pymupdf
from bs4 import BeautifulSoup

from stockintel.core.contracts import RatingActionRecord
from stockintel.core.logging import get_logger
from stockintel.markets.india.cra.base import RatingAgencyAdapter, parse_date, split_title
from stockintel.markets.india.cra.parse import ParsedRating, find_rating_symbols, parse_rating_text

log = get_logger(__name__)
BASE = "https://www.icra.in"


def search_keyword(name: str) -> str:
    """Short keyword for the ICRA search box: core words of the name."""
    words = re.sub(r"[^A-Za-z0-9& ]", " ", name).split()
    stop = {"ltd", "limited", "the", "co", "company", "pvt", "private"}
    words = [w for w in words if w.lower() not in stop]
    return " ".join(words[:3])


def parse_search_page(html: bytes | str) -> list[RatingActionRecord]:
    soup = BeautifulSoup(html, "lxml")
    out: list[RatingActionRecord] = []
    for table in soup.find_all("table"):
        for tr in table.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) < 3:
                continue
            link = tds[2].find("a", href=re.compile(r"ShowRationaleReport\?Id=\d+"))
            d = parse_date(tds[0].get_text(" ", strip=True))
            if not link or not d:
                continue
            rid = re.search(r"Id=(\d+)", link["href"]).group(1)
            title = link.get_text(" ", strip=True)
            name, action_text = split_title(title)
            parsed = parse_rating_text(action_text)
            out.append(
                RatingActionRecord(
                    company_name=name, agency="ICRA", rating=parsed.rating, outlook=parsed.outlook,
                    watch=parsed.watch, action=parsed.action, action_date=d,
                    issuer_not_cooperating=parsed.issuer_not_cooperating,
                    rationale_url=f"{BASE}/Rating/ShowRationalReportFilePdfViewer/{rid}",  # the PDF (the HTML page is only a viewer)
                    instrument=tds[1].get_text(" ", strip=True) or None,
                    source_ref=f"icra:{rid}",
                )
            )
    return out


def parse_rationale_text(text: str) -> ParsedRating | None:
    """Main rating from the "Summary of rating action" part of an ICRA rationale (PDF text)."""
    start = text.find("Summary of rating action")
    end = text.find("Rationale", start + 10) if start >= 0 else -1
    part = text[start:end] if start >= 0 and end > start else text[:3000]
    part = " ".join(part.split())
    if not find_rating_symbols(part):
        return None
    return parse_rating_text(part)


def pdf_first_pages_text(data: bytes, pages: int = 2) -> str:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return "\n".join(doc[i].get_text() for i in range(min(pages, doc.page_count)))


class IcraAdapter(RatingAgencyAdapter):
    agency = "ICRA"
    source = "cra_icra"

    def search(self, keyword: str) -> list[RatingActionRecord]:
        html = self.http.get_bytes("/Rating/AllRatingRationales", params={"Keyword": keyword})
        return parse_search_page(html)

    def company_actions(self, company_name: str) -> list[RatingActionRecord]:
        return self.search(search_keyword(company_name))

    def fill_rating(self, rec: RatingActionRecord) -> None:
        """Read the rationale PDF to get the rating symbol and outlook (one request)."""
        rid = rec.source_ref.split(":")[-1]
        data = self.http.get_bytes(f"/Rating/ShowRationalReportFilePdfViewer/{rid}")
        parsed = parse_rationale_text(pdf_first_pages_text(data))
        if parsed:
            rec.rating = parsed.rating
            rec.outlook = parsed.outlook or rec.outlook
            rec.watch = parsed.watch or rec.watch
            rec.issuer_not_cooperating = rec.issuer_not_cooperating or parsed.issuer_not_cooperating
