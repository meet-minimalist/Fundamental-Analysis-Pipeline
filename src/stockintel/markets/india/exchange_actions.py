"""Public exchange actions against listed companies.

* NSE SOP fines (SEBI LODR non-compliance): ``nsearchives /corporates/content/SOP_E_Noncompliance.xls``
  (an .xlsx file; sheets SOP, SOP_Event_Based, SOP_MPS) -> ``RegulatoryActionRecord`` (NSE, fine)
* NSE non-compliant companies (promoter holding frozen, moved to "Z" category): dated workbook linked
  from ``/static/regulations/listing-compliance/non-compliant-companies-list``
  -> ``RegulatoryActionRecord`` (NSE, other) and ``SurveillanceRecord`` (measure Z)
* ``parse_auditor_resignation(text)``: text parser for auditor-resignation announcements (for the
  exchange announcement collector and the red-flag engine).

BSE fine lists are not collected yet (see report).
"""

from __future__ import annotations

import io
import re
import warnings
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pandas as pd

from stockintel.core.contracts import RegulatoryActionRecord, SurveillanceRecord
from stockintel.core.http import HealthHook, HttpClient
from stockintel.core.logging import get_logger

log = get_logger(__name__)

NSE_SOP_URL = "https://nsearchives.nseindia.com/corporates/content/SOP_E_Noncompliance.xls"
NSE_NONCOMPLIANT_PAGE = "/static/regulations/listing-compliance/non-compliant-companies-list"


def _date(v: Any) -> date | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s.title() if "%b" in fmt or "%B" in fmt else s, fmt).date()
        except ValueError:
            continue
    return None


def _num(v: Any) -> Decimal | None:
    s = re.sub(r"[^0-9.]", "", str(v)) if v is not None else ""
    return Decimal(s) if s and s != "." else None


def _clean(v: Any) -> str:
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()


def _read_sheets(data: bytes) -> dict[str, pd.DataFrame]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return pd.read_excel(io.BytesIO(data), sheet_name=None, header=None)


def _header_row(df: pd.DataFrame, must: str) -> int | None:
    for i in range(min(10, len(df))):
        if any(must.lower() in _clean(v).lower() for v in df.iloc[i].tolist()):
            return i
    return None


def parse_nse_sop_fines(data: bytes) -> list[RegulatoryActionRecord]:
    """All rows of the NSE SOP fines workbook. ``order_date`` = quarter/month of the non-compliance."""
    out: list[RegulatoryActionRecord] = []
    for sheet, df in _read_sheets(data).items():
        h = _header_row(df, "Symbol")
        if h is None:
            continue
        cols = [_clean(c).lower() for c in df.iloc[h].tolist()]

        def col(*keys: str, _cols=cols) -> int | None:
            for i, c in enumerate(_cols):
                if all(k in c for k in keys):
                    return i
            return None

        i_sym, i_name, i_q, i_reg = col("symbol"), col("company name"), col("quarter"), col("regulation")
        i_fine, i_paid, i_waive, i_cat = col("total fine"), col("fine amount paid"), col("waiver"), col("category")
        for _, row in df.iloc[h + 1:].iterrows():
            vals = row.tolist()
            sym = _clean(vals[i_sym]) if i_sym is not None else ""
            name = _clean(vals[i_name]) if i_name is not None else ""
            if not sym or not name or sym.lower() == "nan":
                continue
            q = _date(vals[i_q]) if i_q is not None else None
            reg = _clean(vals[i_reg]) if i_reg is not None else ""
            fine = _num(vals[i_fine]) if i_fine is not None else None
            paid = _clean(vals[i_paid]) if i_paid is not None else ""
            waived = _clean(vals[i_waive]) if i_waive is not None else ""
            cat = _clean(vals[i_cat]) if i_cat is not None else ""
            status = "waived" if waived and waived != "-" else ("paid" if paid and paid != "-" else "unpaid")
            title = f"NSE fine for non-compliance with {reg} ({q.isoformat() if q else 'n/a'}): {name}"
            title += f" - Rs {fine} ({status}{', ' + cat if cat else ''})" if fine is not None else ""
            ref = f"nse_sop:{sheet}:{sym}:{q.isoformat() if q else ''}:{re.sub(r'\s+', '', reg)}"
            out.append(RegulatoryActionRecord(regulator="NSE", action_type="fine", title=title, order_date=q,
                                              amount=fine, url=NSE_SOP_URL, entities=[name, sym],
                                              source_ref=ref[:200]))
    # identical keys can repeat in the workbook; keep the last
    return list({r.source_ref: r for r in out}.values())


@dataclass
class NonCompliance:
    actions: list[RegulatoryActionRecord] = field(default_factory=list)
    z_category: list[SurveillanceRecord] = field(default_factory=list)


def parse_nse_noncompliant(data: bytes, url: str | None, today: date) -> NonCompliance:
    res = NonCompliance()
    for _, df in _read_sheets(data).items():
        h = _header_row(df, "Regulation")
        if h is None:
            continue
        for _, row in df.iloc[h + 1:].iterrows():
            v = row.tolist() + [None] * 9
            sym, name, q, reg = _clean(v[1]), _clean(v[2]), _date(v[3]), _clean(v[4])
            frozen, unfrozen, to_z, from_z = _date(v[5]), _date(v[6]), _date(v[7]), _date(v[8])
            if not sym or not name:
                continue
            title = f"NSE froze promoter holding for non-compliance with {reg} ({q.isoformat() if q else 'n/a'}): {name}"
            if unfrozen:
                title += f"; unfrozen {unfrozen.isoformat()}"
            res.actions.append(RegulatoryActionRecord(
                regulator="NSE", action_type="other", title=title, order_date=frozen or q, url=url,
                entities=[name, sym],
                source_ref=f"nse_noncomp:{sym}:{q.isoformat() if q else ''}:{re.sub(r'\s+', '', reg)}"[:200]))
            if to_z:
                res.z_category.append(SurveillanceRecord(exchange="NSE", symbol=sym, measure="Z", stage=None,
                                                         start_date=to_z, end_date=from_z, as_of=today))
    res.actions = list({r.source_ref: r for r in res.actions}.values())
    latest: dict[str, SurveillanceRecord] = {}  # one Z record per symbol (newest move to Z)
    for z in res.z_category:
        cur = latest.get(z.symbol or "")
        if cur is None or (z.start_date or date.min) >= (cur.start_date or date.min):
            latest[z.symbol or ""] = z
    res.z_category = list(latest.values())
    return res


def find_noncompliant_link(html: str) -> str | None:
    links = re.findall(r"(?:https?:)?//nsearchives\.nseindia\.[a-z]+/+web/mediaattachment/[^\"'\s]*Noncompliant[^\"'\s]*\.xlsx",
                       html, re.I)
    if not links:
        return None
    link = sorted(set(links))[-1]
    return "https:" + link if link.startswith("//") else link


class NseExchangeActions:
    def __init__(self, http: HttpClient | None = None, *, health_hook: HealthHook | None = None):
        self._own = http is None
        self.http = http or HttpClient("nse", health_hook=health_hook)

    def close(self) -> None:
        if self._own:
            self.http.close()

    def sop_fines(self) -> list[RegulatoryActionRecord]:
        return parse_nse_sop_fines(self.http.get_bytes(NSE_SOP_URL))

    def noncompliant(self, today: date | None = None) -> NonCompliance:
        self.http.warmup("/")
        link = find_noncompliant_link(self.http.get_text(NSE_NONCOMPLIANT_PAGE))
        if not link:
            log.warning("NSE non-compliant companies: no workbook link found")
            return NonCompliance()
        return parse_nse_noncompliant(self.http.get_bytes(link), link, today or date.today())


# --------------------------------------------------------------------------- auditor resignation

_AUDITOR = re.compile(r"\b(statutory\s+auditors?|auditors?\b|audit\s+firm|chartered\s+accountants)", re.I)
_RESIGN = re.compile(r"\bresign(?:ed|ation|s)?\b|\bwithdr(?:ew|awn)\s+as\s+auditor", re.I)
_CONCERNS = [
    ("non_cooperation", re.compile(r"non[\s-]?cooperation|not\s+co-?operat|did\s+not\s+(?:provide|furnish)", re.I)),
    ("information_not_provided", re.compile(
        r"(?:information|documents|explanations?|records)\s+(?:were\s+|was\s+|have\s+not\s+been\s+|not\s+)"
        r"(?:not\s+)?(?:provided|furnished|made\s+available|received)|lack\s+of\s+information", re.I)),
    ("insufficient_evidence", re.compile(r"(?:sufficient|appropriate)\s+audit\s+evidence|unable\s+to\s+(?:obtain|verify)",
                                         re.I)),
    ("fraud_or_irregularity", re.compile(r"\bfraud|irregularit|misappropriat|diversion\s+of\s+funds|forensic", re.I)),
    ("disagreement", re.compile(r"disagree|differences?\s+(?:of\s+opinion\s+)?with\s+(?:the\s+)?management", re.I)),
    ("going_concern", re.compile(r"going\s+concern", re.I)),
    ("fees_unpaid", re.compile(r"(?:audit\s+)?fees?\s+(?:not\s+paid|unpaid|outstanding|pending)", re.I)),
]
_BENIGN = re.compile(
    r"pre-?occupation|other\s+(?:professional\s+)?(?:assignments|commitments)|completion\s+of\s+(?:the\s+)?(?:tenure|term)"
    r"|peer\s+review|rotation|not\s+eligible|network\s+firm|personal\s+reasons|health|merger\s+of\s+the\s+(?:audit\s+)?firm",
    re.I,
)
_NO_CONCERN = re.compile(r"no\s+(?:other\s+)?(?:material\s+)?(?:reasons?|concerns?)\s+other\s+than|"
                         r"there\s+(?:are|were)\s+no\s+(?:other\s+)?(?:material\s+)?(?:reasons|concerns)", re.I)


@dataclass
class AuditorResignation:
    is_auditor_resignation: bool
    concerns: list[str] = field(default_factory=list)  # concern codes found in the text
    benign_reason: bool = False
    states_no_concern: bool = False

    @property
    def with_concerns(self) -> bool:
        return self.is_auditor_resignation and bool(self.concerns)


def parse_auditor_resignation(text: str) -> AuditorResignation:
    """Is this an auditor resignation, and does the text give concerns as the reason?

    Concerns are taken only from the text, by keyword groups; a sentence like "there are no
    other material reasons" is reported in ``states_no_concern``.
    """
    text = " ".join((text or "").split())
    is_res = bool(_AUDITOR.search(text) and _RESIGN.search(text))
    concerns = [code for code, rx in _CONCERNS if rx.search(text)] if is_res else []
    return AuditorResignation(is_res, concerns, bool(_BENIGN.search(text)), bool(_NO_CONCERN.search(text)))
