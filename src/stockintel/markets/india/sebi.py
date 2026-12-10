"""SEBI enforcement orders (adjudication, settlement, interim / ex-parte, final, ED/CGM, recovery).

Listing page (first 25 rows, newest first, sets the session cookie):
``/sebiweb/home/HomeAction.do?doListing=yes&sid=2&ssid=<ssid>&smid=<smid>``
Next pages: POST ``/sebiweb/ajax/home/getnewslistinfo.jsp`` (``nextValue`` = page index, ``next=n``);
the same endpoint with ``next=s`` and ``search=<name>`` searches titles.
robots.txt allows these paths (only /js and /css are disallowed).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

from bs4 import BeautifulSoup

from stockintel.core.contracts import RegulatoryActionRecord
from stockintel.core.http import HealthHook, HttpClient
from stockintel.core.logging import get_logger

log = get_logger(__name__)

LISTING = "/sebiweb/home/HomeAction.do"
AJAX = "/sebiweb/ajax/home/getnewslistinfo.jsp"


@dataclass(frozen=True)
class OrderCategory:
    key: str
    ssid: int
    smid: int
    ss_text: str
    sm_text: str
    action_type: str  # default action type for this list


CATEGORIES: dict[str, OrderCategory] = {
    c.key: c
    for c in [
        OrderCategory("chairperson_members", 9, 2, "Orders", "Orders of Chairperson/Members", "order"),
        OrderCategory("settlement", 9, 3, "Orders", "Settlement Orders passed by the Board", "settlement"),
        OrderCategory("adjudication", 9, 6, "Orders", "Orders of AO", "penalty"),
        OrderCategory("ed_cgm", 9, 133, "Orders", "Orders of ED / CGM (Quasi-Judicial Authorities)", "order"),
        OrderCategory("recovery", 50, 0, "Recovery Proceedings", "", "recovery"),
    ]
}

_TITLE_TYPES = [  # (regex, action_type)
    (re.compile(r"exemption order|exemption from", re.I), "other"),
    (re.compile(r"settlement order|summary settlement", re.I), "settlement"),
    (re.compile(r"adjudication order|penalty", re.I), "penalty"),
    (re.compile(r"recovery|notice of demand|attachment|release order|certificate", re.I), "recovery"),
    (re.compile(r"debar|restrain|prohibit", re.I), "debarment"),
]

# --------------------------------------------------------------------------- title parsing

_LEAD_PHRASES = re.compile(
    r"^(?:the\s+)?(?:trading activities of|alleged front running by|front running by|examination in|"
    r"inspection of|investigation in|irregularities in the ipo of|role of|ipo of|dealings? in the scrip of|"
    r"trading in the scrip of|scrip of|shares of|non-compliance (?:with|by)[^,]*? by|complaint against|"
    r"proprietor|unregistered investment adviser\s*-?|unregistered research analyst\s*-?|"
    r"certain entities in|suspected insider trading activity of certain entities in)\s+",
    re.I,
)
_SPLIT = re.compile(r"\s*(?:,|;|\band\s+(?:its|their|others?|ors\.?)\b|&\s*ors\.?|\bviz\.?|\bversus\b|\bv/s\b|\bvs\.?\b)\s*",
                    re.I)


def _clean_entity(text: str) -> str:
    text = re.sub(r"\(formerly known as[^)]*\)|\(earlier known as[^)]*\)", "", text, flags=re.I)
    text = re.sub(r"\[defaulter\]|\(?PAN\s*[:\-–]?\s*[A-Z]{5}\d{4}[A-Z]\)?|\([A-Z]{5}\d{4}[A-Z]\)", "", text, flags=re.I)
    text = re.sub(r"\b(?:and|&)\s+others?\b.*$|\s+and\s+ors\.?$", "", text, flags=re.I)
    text = re.sub(r"\s+(?:suspected|alleged|for|regarding)\s+.*$|\s+its proprietorship firm.*$", "", text, flags=re.I)
    text = re.sub(r"\s*[:\-–]\s*under certificate.*$|\s+under\s+(?:certificate|rc)\b.*$", "", text, flags=re.I)
    prev = None
    while prev != text:
        prev = text
        text = _LEAD_PHRASES.sub("", text.strip())
    text = re.sub(r"\b(?:Mr|Mrs|Ms|Shri|Smt|Dr)\.?\s+", "", text)
    return text.strip(" .,:;-–\"'")


def parse_entities(title: str) -> list[str]:
    """Entity names from an order title ("... in respect of X in the matter of Y")."""
    title = re.sub(r"\s+", " ", title or "").strip()
    found: list[str] = []
    m = re.search(r"\bin the matte?r? of\b\s*-?\s*(.+)$", title, re.I)
    matter = m.group(1) if m else ""
    head = title[: m.start()] if m else title
    r = None
    for phrase in (r"in respect of", r"(?:drawn|issued)\s+against", r"issued to", r"against"):
        r = re.search(rf"\b{phrase}\b\s*-?\s*(.+)$", head, re.I)
        if r:
            break
    parts = []
    if r:
        parts.append(r.group(1))
    if matter:
        parts.append(matter)
    for part in parts:
        for piece in _SPLIT.split(part):
            ent = _clean_entity(piece)
            if len(ent) >= 3 and not re.fullmatch(r"[\d\s/.-]+", ent) and ent.lower() not in {"others", "ors", "proprietorship firm", "its proprietorship firm"}:
                found.append(ent)
    return list(dict.fromkeys(found))


def classify_title(title: str, default: str) -> str:
    for rx, kind in _TITLE_TYPES:
        if rx.search(title):
            return kind
    return default


def source_ref_for(url: str) -> str:
    m = re.search(r"_(\d{4,})\.html", url or "")
    if m:
        return f"sebi:{m.group(1)}"
    return "sebi:" + hashlib.sha1((url or "").encode()).hexdigest()[:20]


def parse_listing_html(html: bytes | str, category: OrderCategory) -> list[RegulatoryActionRecord]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 2:
            continue
        try:
            d = datetime.strptime(tds[0].get_text(" ", strip=True), "%b %d, %Y").date()
        except ValueError:
            continue
        a = tds[1].find("a")
        title = (a.get("title") or a.get_text(" ", strip=True)) if a else tds[1].get_text(" ", strip=True)
        title = re.sub(r"\s+", " ", title).strip()
        url = a.get("href") if a else None
        if url and url.startswith("/"):
            url = "https://www.sebi.gov.in" + url
        out.append(
            RegulatoryActionRecord(
                regulator="SEBI", action_type=classify_title(title, category.action_type), title=title,
                order_date=d, url=url, entities=parse_entities(title), source_ref=source_ref_for(url or title),
            )
        )
    return out


def total_records(html: bytes | str) -> int | None:
    m = re.search(r"of\s+([\d,]+)\s+records", BeautifulSoup(html, "lxml").get_text(" "))
    return int(m.group(1).replace(",", "")) if m else None


class SebiOrders:
    """Collector for SEBI enforcement orders."""

    def __init__(self, http: HttpClient | None = None, *, health_hook: HealthHook | None = None):
        self._own = http is None
        self.http = http or HttpClient("sebi", health_hook=health_hook)

    def close(self) -> None:
        if self._own:
            self.http.close()

    def _list_url(self, cat: OrderCategory) -> str:
        return f"{LISTING}?doListing=yes&sid=2&ssid={cat.ssid}&smid={cat.smid}"

    def _ajax(self, cat: OrderCategory, page: int, search: str = "") -> bytes:
        form = {
            "nextValue": str(page), "next": "s" if search else "n", "search": search, "fromDate": "", "toDate": "",
            "fromYear": "", "toYear": "", "deptId": "-1", "sid": "2", "ssid": str(cat.ssid), "smid": str(cat.smid),
            "ssidhidden": str(cat.ssid), "intmid": "-1", "sText": "Enforcement", "ssText": cat.ss_text,
            "smText": cat.sm_text, "doDirect": "-1",
        }
        headers = {"Referer": self.http.url(self._list_url(cat)), "X-Requested-With": "XMLHttpRequest"}
        return self.http.request("POST", AJAX, data=form, headers=headers).content

    def orders(
        self, since: date, categories: Iterable[str] | None = None, *, max_pages: int = 40
    ) -> list[RegulatoryActionRecord]:
        """Orders dated on or after ``since`` (pages are newest first; stops at older rows)."""
        out: list[RegulatoryActionRecord] = []
        for key in categories or CATEGORIES:
            cat = CATEGORIES[key]
            html = self.http.get_bytes(self._list_url(cat))
            for page in range(max_pages):
                if page:
                    html = self._ajax(cat, page)
                recs = parse_listing_html(html, cat)
                if not recs:
                    break
                out.extend(r for r in recs if r.order_date and r.order_date >= since)
                if min(r.order_date for r in recs if r.order_date) < since:
                    break
            log.info("SEBI %s: %d orders since %s", key, sum(1 for _ in out), since)
        return out

    def search(self, text: str, categories: Iterable[str] | None = None) -> list[RegulatoryActionRecord]:
        """Orders whose title contains ``text`` (first result page per category)."""
        out: list[RegulatoryActionRecord] = []
        for key in categories or ("chairperson_members", "settlement", "adjudication", "ed_cgm"):
            cat = CATEGORIES[key]
            self.http.get_bytes(self._list_url(cat))  # session cookie
            out.extend(parse_listing_html(self._ajax(cat, 0, search=text), cat))
        return out
