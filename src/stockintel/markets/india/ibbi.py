"""IBBI public announcements (CIRP, liquidation, voluntary liquidation, pre-pack).

Page: ``https://ibbi.gov.in/public-announcement?ann=<type>&title=<debtor name>&page=<n>`` (newest first).
Only the "Name of Corporate Debtor" column is an entity; the applicant (often a creditor such as a
listed company) is NOT the company in insolvency.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from bs4 import BeautifulSoup

from stockintel.core.contracts import RegulatoryActionRecord
from stockintel.core.http import HealthHook, HttpClient
from stockintel.core.logging import get_logger

log = get_logger(__name__)
PAGE = "/public-announcement"
ANN_TYPES = [
    "Public Announcement of Corporate Insolvency Resolution Process",
    "Public Announcement of Liquidation Process",
    "Public Announcement of Voluntary Liquidation Process",
    "Public Announcement for Pre-pack Process",
]


def _action_type(kind: str) -> str:
    return "other" if "voluntary" in kind.lower() else "insolvency"


def parse_announcements(html: bytes | str) -> list[RegulatoryActionRecord]:
    soup = BeautifulSoup(html, "lxml")
    table = soup.find("table")
    out = []
    if not table:
        return out
    for tr in table.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 7:
            continue
        cell = [" ".join(td.get_text(" ", strip=True).split()) for td in tds]
        kind, ann_date, last_date, debtor, applicant, ip = cell[:6]
        try:
            d = datetime.strptime(ann_date, "%d-%m-%Y").date()
        except ValueError:
            d = None
        a = tds[6].find("a", href=True)
        url = re.sub(r"(?<!:)//+", "/", a["href"]) if a else None
        if url and url.startswith("/"):
            url = "https://ibbi.gov.in" + url
        short = kind.replace("Public Announcement of ", "").replace("Public Announcement for ", "")
        title = f"IBBI: {short} - {debtor} (applicant: {applicant}; IP: {ip})"
        key = url.rsplit("/", 1)[-1] if url else f"{debtor}:{ann_date}:{short}"
        out.append(RegulatoryActionRecord(regulator="IBBI", action_type=_action_type(kind), title=title,
                                          order_date=d, url=url, entities=[debtor],
                                          source_ref=f"ibbi_pa:{key}"[:200]))
    return out


class IbbiAnnouncements:
    def __init__(self, http: HttpClient | None = None, *, health_hook: HealthHook | None = None):
        self._own = http is None
        self.http = http or HttpClient("ibbi", health_hook=health_hook)

    def close(self) -> None:
        if self._own:
            self.http.close()

    def recent(self, since: date, *, max_pages: int = 20) -> list[RegulatoryActionRecord]:
        out: list[RegulatoryActionRecord] = []
        for page in range(1, max_pages + 1):
            recs = parse_announcements(self.http.get_bytes(PAGE, params={"page": page}))
            dated = [r for r in recs if r.order_date]
            if not dated:
                break
            out.extend(r for r in dated if r.order_date >= since)
            if min(r.order_date for r in dated) < since:
                break
        return out

    def search(self, debtor_name: str) -> list[RegulatoryActionRecord]:
        return parse_announcements(self.http.get_bytes(PAGE, params={"ann": "", "title": debtor_name, "date": ""}))
