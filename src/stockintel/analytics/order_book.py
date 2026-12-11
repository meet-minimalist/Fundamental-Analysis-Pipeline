"""Order book (module 12): order book value, inflows, Reg 30 order wins and years of visibility.

Inputs
------
* Extracted facts of module ``order_book`` (``extract/order_book.py``): ``order_book`` (value as text,
  as-of text), ``order_inflow`` (value, period text), ``execution_period``. Also ``reg30`` facts with key
  ``order_win`` (``extract/reg30.py``).
* Reg 30 announcements with the tag ``order_win`` (``announcement.classified_tags``; the rules of
  ``markets/india/announcement_rules.py`` are applied again when the tags are empty).
* Revenue from XBRL (``FinData``).

Amounts are parsed **in code** from the text (``parse_amounts``): "Rs 1,234 crore", "INR 56.7 Cr",
"USD 12 million", "₹ 450 lakh", "Rs. 1,23,45,678". Everything is converted to INR crore. Foreign
currencies use the static rates in ``FX_TO_INR`` (approximate; the record shows the rate it used).

Metrics (``MetricRecord``)
--------------------------
* ``order_book_to_revenue`` (years) = latest disclosed order book (INR) / revenue TTM (INR) at the
  latest quarter end on or before the order-book date. "Years of visibility".
* ``order_book_cr`` (INR crore) for every disclosed date; ``order_book_growth_yoy`` (pct) when a value
  about 12 months earlier exists (10-14 months).
* ``order_wins_q_cr`` (INR crore, period type Q): sum of parsed Reg 30 order wins per fiscal quarter;
  ``meta`` has the count and the number of wins without a parsable value.
* ``order_wins_4q_cr`` (TTM) and ``order_wins_to_revenue`` (wins of the last 4 quarters / revenue TTM).

Only order-driven companies get these metrics (``is_order_driven``): an order-driven industry, or a
capital-goods / construction company that discloses an order book or Reg 30 order wins.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from stockintel.analytics.timeseries import FinData, metric, safe_div
from stockintel.core.contracts import MetricRecord
from stockintel.core.periods import add_months, fiscal_quarter, fiscal_year, previous_quarter_end, quarter_end

CRORE = 1e7  # INR per crore

# Approximate INR rates for foreign-currency amounts. TODO(shared): an FX source (RBI reference rate).
FX_TO_INR: dict[str, float] = {"INR": 1.0, "USD": 88.0, "EUR": 102.0, "GBP": 118.0, "JPY": 0.58, "AED": 24.0,
                               "SAR": 23.5, "AUD": 57.0, "CAD": 63.0, "SGD": 68.0, "CNY": 12.2}

_CUR_WORDS = {
    "rs": "INR", "rs.": "INR", "inr": "INR", "₹": "INR", "rupees": "INR", "rupee": "INR", "`": "INR",
    "usd": "USD", "us$": "USD", "$": "USD", "us dollar": "USD", "us dollars": "USD", "dollars": "USD",
    "eur": "EUR", "euro": "EUR", "euros": "EUR", "€": "EUR", "gbp": "GBP", "£": "GBP", "jpy": "JPY",
    "aed": "AED", "sar": "SAR", "aud": "AUD", "cad": "CAD", "sgd": "SGD", "cny": "CNY", "rmb": "CNY",
}
# multiplier to "units of the currency"
_UNIT_MULT = {
    "lakh crore": 1e12, "lakh crores": 1e12, "lac crore": 1e12, "crore": 1e7, "crores": 1e7, "cr": 1e7,
    "crs": 1e7, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "million": 1e6, "millions": 1e6, "mn": 1e6,
    "mio": 1e6, "billion": 1e9, "billions": 1e9, "bn": 1e9, "thousand": 1e3, "k": 1e3,
}
_CUR = r"(?P<cur>rs\.?|inr|₹|rupees?|usd|us\s?\$|\$|us\s+dollars?|eur(?:os?)?|€|gbp|£|jpy|aed|sar|aud|cad|sgd|cny|rmb)"
_CUR2 = _CUR.replace("?P<cur>", "?P<cur2>")
_NUM = r"(?P<num>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_UNIT = (r"(?P<unit>lakh\s+crores?|lac\s+crores?|crores?|crs?\.?|lakhs?|lacs?|millions?|mn|mio|billions?|bn"
         r"|thousand|k)(?![a-z])")
_AMOUNT = re.compile(
    rf"(?:{_CUR}\s*\.?\s*{_NUM}\s*(?:/-)?[\s-]*(?:{_UNIT})?)|(?:{_NUM.replace('?P<num>', '?P<num2>')}[\s-]*"
    rf"{_UNIT.replace('?P<unit>', '?P<unit2>')}\s*(?:of\s+)?{_CUR2}?)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Amount:
    value_cr: float  # INR crore
    currency: str
    original: float  # value in the currency (units)
    text: str
    fx_rate: float | None = None  # INR per unit, for foreign currencies

    def as_dict(self) -> dict[str, Any]:
        d = {"value_cr": round(self.value_cr, 4), "currency": self.currency, "text": self.text}
        if self.fx_rate is not None:
            d["fx_rate_assumed"] = self.fx_rate
        return d


def _cur_code(tok: str | None) -> str | None:
    if not tok:
        return None
    t = re.sub(r"\s+", " ", tok.strip().lower())
    t = t.replace("us $", "us$")
    return _CUR_WORDS.get(t) or _CUR_WORDS.get(t.rstrip("."))


def parse_amounts(text: str | None, default_currency: str | None = None) -> list[Amount]:
    """All money amounts in ``text``, converted to INR crore.

    An amount needs a currency or a size word (crore, lakh, million ...). A size word without a
    currency counts as INR (or ``default_currency``). A plain rupee number without a size word
    ("Rs. 1,23,45,678") needs at least 6 digits, so face values ("Rs. 10/- each") are skipped.
    """
    out: list[Amount] = []
    if not text:
        return out
    text = html.unescape(text)
    for mt in _AMOUNT.finditer(text):
        g = mt.groupdict()
        num_s = g.get("num") or g.get("num2")
        unit_s = (g.get("unit") or g.get("unit2") or "").lower()
        cur = _cur_code(g.get("cur") or g.get("cur2"))
        if not num_s:
            continue
        if not unit_s and not cur:
            continue
        num = float(num_s.replace(",", ""))
        unit_key = re.sub(r"\s+", " ", unit_s.rstrip(".")).strip()
        if unit_key == "k" and not cur:
            continue
        mult = _UNIT_MULT.get(unit_key, 1.0)
        if not unit_key:  # plain amount
            if len(re.sub(r"\D", "", num_s.split(".")[0])) < 6:
                continue
        cur = cur or default_currency or "INR"
        rate = FX_TO_INR.get(cur)
        if rate is None:
            continue
        units = num * mult
        inr = units * rate
        out.append(Amount(inr / CRORE, cur, units, mt.group(0).strip(), None if cur == "INR" else rate))
    return out


def parse_order_value(subject: str | None, body: str | None = None) -> Amount | None:
    """Order value of an order-win announcement: the first amount of the subject, else of the body.

    Amounts that the text calls an order *book* or a turnover are skipped ("order book stands at ...").
    """
    for raw in (subject, body):
        text = html.unescape(raw or "")
        for a in parse_amounts(text):
            start = text.find(a.text)
            before = text[max(0, start - 40):start].lower()
            if re.search(r"order\s*book|backlog|turnover|revenue|net worth|market cap", before):
                continue
            return a
    return None


# --------------------------------------------------------------------------- order-driven detection

STRONG_ORDER_INDUSTRIES = re.compile(
    r"civil construction|heavy electrical|aerospace|defen[cs]e|ship ?build|railway wagon|construction & engineering"
    r"|engineering services|dredging|power - transmission|telecom - equipment|industrial machinery|compressors, pumps",
    re.I,
)
WEAK_ORDER_SECTORS = re.compile(r"capital goods|construction|electrical equipment|industrial products|"
                                r"industrial manufacturing|telecommunication", re.I)


def is_order_driven(
    industry_cols: Sequence[str | None], *, order_book_disclosed: bool = False, order_win_count: int = 0
) -> tuple[bool, str]:
    """(order_driven, reason) from the four industry columns + presence of order-book disclosures."""
    text = " | ".join(c for c in industry_cols if c)
    if STRONG_ORDER_INDUSTRIES.search(text):
        return True, f"order-driven industry ({STRONG_ORDER_INDUSTRIES.search(text).group(0)})"
    if order_book_disclosed:
        return True, "company discloses an order book"
    if WEAK_ORDER_SECTORS.search(text) and order_win_count >= 2:
        return True, f"capital goods / construction with {order_win_count} Reg 30 order wins"
    return False, "not an order-driven industry and no order-book disclosure"


# --------------------------------------------------------------------------- Reg 30 order wins


@dataclass
class OrderWin:
    announced_at: datetime
    subject: str
    amount: Amount | None
    exchange_ref: str | None = None
    counterparty: str | None = None


@dataclass
class QuarterWins:
    quarter_end: date
    count: int = 0
    value_cr: float = 0.0
    unparsed: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)


def order_wins_from_announcements(rows: Iterable[Any]) -> list[OrderWin]:
    """Order wins from announcement rows (ORM objects or dicts with subject, body, announced_at, tags).

    A row counts when its tags contain ``order_win``; rows without tags are classified again with the
    announcement rules. NSE and BSE copies of the same event (same day, same parsed value) count once.
    """
    from stockintel.markets.india.announcement_rules import classify_announcement

    out: list[OrderWin] = []
    seen: set[tuple[date, float | None, str]] = set()
    for r in rows:
        get = (lambda k, _r=r: _r.get(k)) if isinstance(r, dict) else (lambda k, _r=r: getattr(_r, k, None))
        tags = list(get("classified_tags") or [])
        if not tags:
            _t, _c, tags = classify_announcement({"category": get("category"), "subcategory": get("subcategory"),
                                                  "subject": get("subject"), "body": get("body")})
        if "order_win" not in tags:
            continue
        subject, body = get("subject") or "", get("body") or ""
        amt = parse_order_value(subject, body)
        at = get("announced_at")
        key = (at.date() if at else date.min, round(amt.value_cr, 2) if amt else None,
               "" if amt else re.sub(r"\W+", "", subject.lower())[:60])
        if key in seen:
            continue
        seen.add(key)
        out.append(OrderWin(at, subject, amt, get("exchange_ref")))
    return sorted(out, key=lambda w: w.announced_at)


def wins_by_quarter(wins: Iterable[OrderWin], fy_end_month: int = 3) -> dict[date, QuarterWins]:
    out: dict[date, QuarterWins] = {}
    for w in wins:
        d = w.announced_at.date()
        qe = quarter_end(fiscal_year(d, fy_end_month), fiscal_quarter(d, fy_end_month), fy_end_month)
        q = out.setdefault(qe, QuarterWins(qe))
        q.count += 1
        if w.amount is None:
            q.unparsed += 1
        else:
            q.value_cr += w.amount.value_cr
        q.items.append({"date": d.isoformat(), "subject": w.subject[:200],
                        **({"value_cr": round(w.amount.value_cr, 2), "value_text": w.amount.text} if w.amount else {})})
    return dict(sorted(out.items()))


# --------------------------------------------------------------------------- order book facts


@dataclass
class OrderBookPoint:
    as_of: date
    value_cr: float
    text: str
    quote: str | None = None
    page: int | None = None
    document_id: int | None = None


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def parse_as_of(text: str | None, fallback: date | None = None, fy_end_month: int = 3) -> date | None:
    """Date from texts like "31st March 2026", "as on Sep 30, 2025", "Q2 FY26", "FY25", "H1FY26"."""
    if not text:
        return fallback
    t = text.lower()
    mt = re.search(r"(\d{1,2})(?:st|nd|rd|th)?[\s\-/.,]*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
                   r"[\s\-/.,']*(\d{2,4})", t)
    if mt:
        y = int(mt.group(3))
        y = y + 2000 if y < 100 else y
        try:
            return date(y, _MONTHS[mt.group(2)], int(mt.group(1)))
        except ValueError:
            pass
    mt = re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*(\d{1,2})(?:st|nd|rd|th)?,?\s*"
                   r"(\d{4})", t)
    if mt:
        try:
            return date(int(mt.group(3)), _MONTHS[mt.group(1)], int(mt.group(2)))
        except ValueError:
            pass
    mt = re.search(r"\b(q[1-4]|h1|h2|9m)\s*'?\s*fy\s*'?(\d{2,4})\b", t) or re.search(r"\bfy\s*'?(\d{2,4})\s*(q[1-4]|h1|h2|9m)\b", t)
    if mt:
        a, b = mt.group(1), mt.group(2)
        part, yy = (a, b) if a[0] in "qh9" else (b, a)
        fy = int(yy) + 2000 if int(yy) < 100 else int(yy)
        q = {"q1": 1, "q2": 2, "q3": 3, "q4": 4, "h1": 2, "h2": 4, "9m": 3}[part]
        return quarter_end(fy, q, fy_end_month)
    mt = re.search(r"\bfy\s*'?(\d{2,4})\b", t)
    if mt:
        fy = int(mt.group(1)) + 2000 if int(mt.group(1)) < 100 else int(mt.group(1))
        return quarter_end(fy, 4, fy_end_month)
    return fallback


def order_book_points(facts: Iterable[Any], fy_end_month: int = 3) -> list[OrderBookPoint]:
    """Order book values from validated facts (``module`` order_book, key ``order_book``), one per date."""
    by_date: dict[date, OrderBookPoint] = {}
    for f in facts:
        get = (lambda k, _f=f: _f.get(k)) if isinstance(f, dict) else (lambda k, _f=f: getattr(_f, k, None))
        if get("key") != "order_book":
            continue
        value = get("value") or {}
        amts = parse_amounts(value.get("value_text"))
        if not amts:
            continue
        as_of = parse_as_of(value.get("as_of_text"), get("period_end"), fy_end_month)
        if as_of is None:
            continue
        p = OrderBookPoint(as_of, amts[0].value_cr, amts[0].text, get("quote"), get("page"), get("document_id"))
        if as_of not in by_date or p.value_cr > by_date[as_of].value_cr:  # the total, not a part
            by_date[as_of] = p
    return [by_date[d] for d in sorted(by_date)]


# --------------------------------------------------------------------------- metrics


def _revenue_ttm_cr(fd: FinData | None, as_of: date) -> tuple[float | None, date | None, str]:
    if fd is None or fd.empty:
        return None, None, "no XBRL revenue"
    qe = quarter_end(fiscal_year(as_of, fd.fy_end_month), fiscal_quarter(as_of, fd.fy_end_month), fd.fy_end_month)
    if qe > as_of:
        qe = previous_quarter_end(qe, fd.fy_end_month)
    for _ in range(3):  # allow the latest results to be up to 2 quarters older
        v = fd.ttm("revenue", qe)
        if v.value:
            return v.value / CRORE, qe, v.how
        qe = previous_quarter_end(qe, fd.fy_end_month)
    return None, None, "revenue TTM not available"


def compute_order_book_metrics(
    isin: str,
    *,
    fd: FinData | None,
    facts: Sequence[Any] = (),
    announcements: Sequence[Any] = (),
    industry_cols: Sequence[str | None] = (),
    today: date | None = None,
) -> tuple[list[MetricRecord], dict[str, Any]]:
    """Metrics + summary dict for one company."""
    basis = fd.basis if fd is not None else "consolidated"
    fy_end_month = fd.fy_end_month if fd is not None else 3
    points = order_book_points(facts, fy_end_month)
    wins = order_wins_from_announcements(announcements)
    reg30_wins = [f for f in facts if (f.get("module") if isinstance(f, dict) else getattr(f, "module", None)) == "reg30"
                  and (f.get("key") if isinstance(f, dict) else getattr(f, "key", None)) == "order_win"]
    driven, why = is_order_driven(industry_cols, order_book_disclosed=bool(points),
                                  order_win_count=len(wins) + len(reg30_wins))
    summary: dict[str, Any] = {"order_driven": driven, "reason": why, "order_book": [], "wins_by_quarter": [],
                               "inflows": [], "execution_period": None}
    out: list[MetricRecord] = []
    if not driven:
        return out, summary

    for f in facts:
        get = (lambda k, _f=f: _f.get(k)) if isinstance(f, dict) else (lambda k, _f=f: getattr(_f, k, None))
        v = get("value") or {}
        if get("key") == "order_inflow":
            a = parse_amounts(v.get("value_text"))
            summary["inflows"].append({"period_text": v.get("period_text"), "value_text": v.get("value_text"),
                                       "value_cr": round(a[0].value_cr, 2) if a else None, "page": get("page")})
        elif get("key") == "execution_period" and summary["execution_period"] is None:
            summary["execution_period"] = v.get("text")

    # order book
    for p in points:
        out.append(metric(isin, "order_book_cr", p.value_cr, p.as_of, "I", basis, "INR crore", source="extracted_fact",
                          value_text=p.text, page=p.page, document_id=p.document_id))
        summary["order_book"].append({"as_of": p.as_of.isoformat(), "value_cr": round(p.value_cr, 2), "text": p.text,
                                      "page": p.page})
        prev = [q for q in points if 10 <= (p.as_of.year - q.as_of.year) * 12 + p.as_of.month - q.as_of.month <= 14]
        if prev:
            g = (p.value_cr - prev[-1].value_cr) / prev[-1].value_cr * 100.0 if prev[-1].value_cr else None
            out.append(metric(isin, "order_book_growth_yoy", g, p.as_of, "I", basis, "pct",
                              base_date=prev[-1].as_of.isoformat()))
    if points:
        last = points[-1]
        rev, qe, how = _revenue_ttm_cr(fd, last.as_of)
        ratio = safe_div(last.value_cr, rev)
        out.append(metric(isin, "order_book_to_revenue", ratio, last.as_of, "I", basis, "years",
                          None if ratio is not None else how, order_book_cr=round(last.value_cr, 2),
                          revenue_ttm_cr=round(rev, 2) if rev else None, revenue_quarter=qe.isoformat() if qe else None,
                          formula="order book / revenue TTM"))
        summary["years_of_visibility"] = round(ratio, 2) if ratio is not None else None
    else:
        end = today or date.today()
        out.append(metric(isin, "order_book_to_revenue", None, end, "I", basis, "years", "order book not disclosed"))

    # Reg 30 order wins
    byq = wins_by_quarter(wins, fy_end_month)
    for qe, q in byq.items():
        out.append(metric(isin, "order_wins_q_cr", q.value_cr if q.count > q.unparsed else None, qe, "Q", basis,
                          "INR crore", None if q.count > q.unparsed else "order values not stated",
                          count=q.count, unparsed=q.unparsed))
        summary["wins_by_quarter"].append({"quarter_end": qe.isoformat(), "count": q.count,
                                           "value_cr": round(q.value_cr, 2), "unparsed": q.unparsed, "items": q.items})
    if byq:
        last_q = max(byq)
        first_q = add_months(last_q, -9)
        window = [q for d, q in byq.items() if first_q <= d <= last_q]
        count, unparsed = sum(q.count for q in window), sum(q.unparsed for q in window)
        total = sum(q.value_cr for q in window) if count > unparsed else None
        why = None if total is not None else "order values not stated"
        out.append(metric(isin, "order_wins_4q_cr", total, last_q, "TTM", basis, "INR crore", why,
                          count=count, unparsed=unparsed, note="sum of Reg 30 order wins with a stated value"))
        rev, rq, how = _revenue_ttm_cr(fd, last_q)
        out.append(metric(isin, "order_wins_to_revenue", safe_div(total, rev), last_q, "TTM", basis, "x",
                          why or (None if rev else how), revenue_ttm_cr=round(rev, 2) if rev else None))
    return out, summary

