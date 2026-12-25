"""Management guidance (promises) from earnings-call transcripts and investor presentations.

The LLM finds forward-looking statements and copies them as text (target and period words).
Code does the rest:

* ``metric`` comes from a fixed vocabulary (``METRICS``); other words map to ``other``.
* ``parse_target(text)`` reads the numbers of the target: low / high and unit
  (``pct``, ``bps``, ``inr_cr``, ``x``, ``mw``, ``tonnes`` ...). A number is used only when it is
  also in the verbatim quote, so the LLM cannot invent a figure.
* ``parse_due_period(text, made_on)`` turns period words into the last day of a fiscal period
  with ``stockintel.core.periods``: "by FY27", "FY2026-27", "Q3 FY27", "H2", "next two quarters",
  "this year", "next year", "by March 2027", "in the next 3 years" ...
* Speaker: the LLM may name it; else code takes the nearest ``Name:`` line above the quote.

``save_guidance`` writes the ``guidance`` table (owned by this package) and de-duplicates
guidance that is repeated in later calls: a repeat (same metric, same due period, similar target)
is not a new row; it is added to ``resolution["repeated_in"]`` of the first row.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from rapidfuzz import fuzz
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core.contracts import Evidence, ExtractedFactRecord, GuidanceRecord
from stockintel.core.logging import get_logger
from stockintel.core.periods import (
    add_months,
    fiscal_quarter,
    fiscal_year,
    fiscal_year_end,
    month_end,
    previous_quarter_end,
    quarter_end,
)
from stockintel.extract.base import (
    ExtractionInput,
    ExtractionResult,
    Extractor,
    FactDraft,
    TextWindow,
    register_extractor,
)
from stockintel.extract.evidence import normalize_text, numbers_in
from stockintel.extract.speakers import ANALYST, MANAGEMENT, MODERATOR, annotate, role_of, speaker_roles
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

log = get_logger(__name__)

MODULE = "guidance"

METRICS: tuple[str, ...] = (
    "revenue_growth", "revenue", "ebitda_margin", "pat_margin", "volume_growth", "capex", "capacity",
    "plant_commissioning", "order_inflow", "order_book", "debt_reduction", "market_share", "new_product", "other",
)
NUMERIC_METRICS = {"revenue_growth", "revenue", "ebitda_margin", "pat_margin", "capex", "debt_reduction"}
TEXT_METRICS = {"plant_commissioning", "new_product", "capacity", "order_inflow", "order_book", "market_share",
                "volume_growth", "other"}

MetricName = Literal[
    "revenue_growth", "revenue", "ebitda_margin", "pat_margin", "volume_growth", "capex", "capacity",
    "plant_commissioning", "order_inflow", "order_book", "debt_reduction", "market_share", "new_product", "other",
]


# --------------------------------------------------------------------------- LLM schema + prompt


class GuidanceItem(EvidenceItem):
    metric: MetricName
    target_text: str = Field(description="The target in the words of the text, e.g. '15-18% revenue growth'.")
    period_text: str | None = Field(default=None, description="Period words as written, e.g. 'by FY27', 'H2'.")
    speaker: str | None = Field(default=None, description="Name of the person who said it, if shown.")


class GuidanceOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    guidance: list[GuidanceItem] = Field(default_factory=list)


GUIDANCE_PROMPT = register(
    PromptTemplate(
        name="guidance",
        description="Forward-looking management guidance from transcripts and presentations (v2: examples, roles).",
        system=(
            "You read earnings-call transcripts and investor presentations of Indian listed companies.\n"
            "Find GUIDANCE: a target for the FUTURE that the company's MANAGEMENT states, with a number or a date.\n\n"
            "Rules:\n"
            "1. Only management. In transcripts each turn starts with 'Name [role]:'. Use only text after "
            "'[management]:'. A question by an '[analyst]' is never guidance, even when management answers 'yes'; "
            "then quote management's answer only if it states the target itself.\n"
            "2. Only the future, seen from the document date. Results already reported (last quarter, H1, last "
            "year, 'we achieved', 'was', 'grew') are NOT guidance.\n"
            "3. Only concrete targets: a number (growth %, margin %, amount, capacity, days) or a date / period for "
            "an event (plant start, product launch). Vague words without a number or date are NOT guidance.\n"
            "4. One item per target. If one sentence has two targets (revenue growth and margin), give two items.\n\n"
            "Examples (management speaking, document date 2026-10-30):\n"
            "- 'We expect revenue growth of 18 to 20% for FY27.' -> metric revenue_growth, target_text "
            "'revenue growth of 18 to 20%', period_text 'FY27'.\n"
            "- 'The new plant will be commissioned by March 2027.' -> metric plant_commissioning, target_text "
            "'new plant will be commissioned', period_text 'by March 2027'.\n"
            "- 'Capex for this year will be around Rs 400 crores.' -> metric capex, target_text "
            "'around Rs 400 crores', period_text 'this year'.\n"
            "- 'We are targeting working capital of around 100 days by year end.' -> metric other, target_text "
            "'working capital of around 100 days', period_text 'by year end'.\n"
            "NOT guidance:\n"
            "- 'We recorded order inflows of Rs 4,102 crores in H1.' (past result)\n"
            "- 'We remain optimistic about the coming quarters.' (no number, no date)\n"
            "- 'We will have a very strong order book.' (no number)\n"
            "- Analyst: 'So should we assume 25% margin next year?' (an analyst question)\n\n"
            "For each item return:\n"
            "- metric: one of " + ", ".join(METRICS) + ". Use 'other' when no name fits (working capital days, "
            "ROCE, debt days, share of a segment in revenue, ...).\n"
            "- target_text: the target in the words of the text (copy numbers exactly).\n"
            "- period_text: the period words exactly as written ('by FY27', 'next two quarters', 'H2'), or null.\n"
            "- speaker: the name before '[management]:', or null.\n"
            "If there is no guidance in the text, return an empty list.\n\n" + EVIDENCE_RULES
        ),
        user=(
            "Company: {{ company }}\nDocument: {{ doc_type }} {{ title }}\n"
            "{% if doc_date %}Document date: {{ doc_date }}\n{% endif %}"
            "{% if period %}Results period: quarter ended {{ period }}\n{% endif %}\n{{ text }}"
        ),
    )
)

_NUMBER = re.compile(r"\d")


@register_extractor
class GuidanceExtractor(Extractor):
    module = MODULE
    doc_types = ("transcript", "presentation")
    section_types = ()
    output_schema = GuidanceOutput
    prompt = GUIDANCE_PROMPT
    max_whole_doc_pages = 60

    def windows(self, inp: ExtractionInput, max_tokens: int) -> list[TextWindow]:
        """Transcripts: speaker lines get their role ('Name [management]:') before the model reads them."""
        roles = speaker_roles(inp.pages)
        if any(r == MANAGEMENT for r in roles.values()):
            inp = replace(inp, pages=annotate(inp.pages, roles))
        return super().windows(inp, max_tokens)

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: GuidanceOutput = output
        roles = speaker_roles(inp.pages)
        drafts = []
        for g in out.guidance:
            if not g.target_text.strip():
                continue
            # code filters: a target needs a number or a period; analysts and the moderator give no guidance
            if not _NUMBER.search(g.target_text) and not (g.period_text or "").strip():
                continue
            speaker = g.speaker
            page = g.evidence.page
            if page and 1 <= page <= len(inp.pages):
                speaker = speaker_before(inp.pages[page - 1], g.evidence.quote) or speaker
            # a strong reader judges the speaker from the text; names in code are only a guard for small models
            if not self.trusted_reader and role_of(speaker, roles) in (ANALYST, MODERATOR):
                continue
            drafts.append(FactDraft(g.metric, g.model_dump(exclude={"evidence"}), g.evidence))
        return drafts


# --------------------------------------------------------------------------- numbers of a target

_NUM = r"(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_RANGE = re.compile(rf"{_NUM}\s*(%|percent|per\s*cent)?\s*(?:-|–|—|to|and)\s*{_NUM}", re.I)
_SINGLE = re.compile(_NUM)
_UNITS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("bps", re.compile(r"\b(bps|basis\s+points?)\b", re.I)),
    ("pct", re.compile(r"%|\bper\s*cent\b|\bpercent(age)?\b", re.I)),
    ("inr_cr", re.compile(r"\b(cr|crores?|crs)\b", re.I)),
    ("inr_lakh", re.compile(r"\b(lakhs?|lacs?)\b", re.I)),
    ("inr_bn", re.compile(r"\b(bn|billion)\b", re.I)),
    ("inr_mn", re.compile(r"\b(mn|million)\b", re.I)),
    ("mw", re.compile(r"\b(mw|megawatts?|gw)\b", re.I)),
    ("tonnes", re.compile(r"\b(mtpa|tpa|tonnes?|tons?|mt)\b", re.I)),
    ("x", re.compile(r"\d\s*x\b|\btimes\b", re.I)),
)
_CR_PER_UNIT = {"inr_cr": 1.0, "inr_lakh": 0.01, "inr_bn": 100.0, "inr_mn": 0.1}
_SCALE = {"thousand": 1e3, "lakh": 1e5, "lac": 1e5, "million": 1e6, "mn": 1e6, "crore": 1e7, "cr": 1e7,
          "billion": 1e9, "bn": 1e9}
_SCALE_RX = r"(?:(thousand|lakh|lac|million|mn|crore|cr|billion|bn)s?\b\.?\s*)?"
_FOREIGN = (("usd", r"us\s?\$|usd|\$|(?:us\s+)?dollars?"), ("eur", r"eur(?:os?)?|\u20ac"), ("gbp", r"gbp|\u00a3|pounds?"))
_QUANTITY = (("litres", r"lit(?:re|er)s?|ltrs?"), ("km", r"kms?|kilomet(?:re|er)s?"),
             ("tonnes", r"tonnes?|tons?|mt|metric\s+tons?"),
             ("units", r"units|sets|buses|pieces|pcs|vehicles|cars|sound\s?boxes|spindles|shirts|customers|branches|screens"),
             ("sq ft", r"sq\.?\s*(?:ft|feet)|square\s+feet"))


def _other_measure(text: str, start: int, end: int) -> tuple[str, float] | None:
    """(unit, factor) when the number at ``start:end`` is foreign money or a physical quantity, not rupees."""
    before, after = text[:start], text[end:]
    mt = re.match(r"\s*\+?\s*" + _SCALE_RX, after, re.I)
    word = (mt.group(1) or "").lower() if mt else ""
    factor, rest = _SCALE.get(word, 1.0), after[mt.end():] if mt else after
    for code, rx in _FOREIGN:
        if re.search(rf"(?:{rx})\s*$", before, re.I) or re.match(rf"(?:{rx})(?![a-z])", rest, re.I):
            return (f"{code}_mn", factor / 1e6) if word else (code, 1.0)
    for name, rx in _QUANTITY:
        if re.match(rf"(?:{rx})\b", rest, re.I):
            return name, factor
    return None


_YEARLIKE = re.compile(r"^(19|20)\d{2}$")
_LOWER_ONLY = re.compile(r"\b(at\s+least|minimum|more\s+than|over|above|upwards\s+of|in\s+excess\s+of|north\s+of)\b", re.I)
_UPPER_ONLY = re.compile(r"\b(up\s+to|upto|at\s+most|maximum|below|less\s+than|under)\b", re.I)


def _f(tok: str) -> float:
    return float(tok.replace(",", ""))


def _is_period_number(text: str, start: int, end: int, tok: str) -> bool:
    """True for numbers that are part of a period ("FY27", "Q3", "H2", "2026", "next 2 years")."""
    before = text[max(0, start - 3) : start].lower()
    after = text[end : end + 8].lower()
    if re.search(r"(fy|q|h)\s?$", before) or re.match(r"\s*-\s*\d{2}\b", after) and _YEARLIKE.match(tok):
        return True
    if _YEARLIKE.match(tok.replace(",", "")) and "%" not in after[:2] and not re.match(r"\s*(cr|crore)", after):
        return True
    return bool(re.match(r"\s*(years?|quarters?|months?|yrs?)\b", after))


def parse_target(text: str) -> tuple[float | None, float | None, str | None]:
    """(low, high, unit) of a target text. Money is converted to INR crore (unit ``inr_cr``).

    "15-18% growth" -> (15, 18, "pct"); "at least 20%" -> (20, None, "pct");
    "Rs 500 crore capex" -> (500, 500, "inr_cr"); "100 bps margin gain" -> (100, 100, "bps").
    """
    if not text:
        return None, None, None
    unit = next((name for name, rx in _UNITS if rx.search(text)), None)
    low = high = None
    other = None
    for mt in _RANGE.finditer(text):
        a, b = mt.group(1), mt.group(3)
        if _is_period_number(text, mt.start(1), mt.end(1), a) or _is_period_number(text, mt.start(3), mt.end(3), b):
            continue
        low, high = sorted((_f(a), _f(b)))
        other = _other_measure(text, mt.start(1), mt.end(3))
        break
    if low is None:
        for mt in _SINGLE.finditer(text):
            tok = mt.group(1)
            if _is_period_number(text, mt.start(1), mt.end(1), tok):
                continue
            low = high = _f(tok)
            other = _other_measure(text, mt.start(1), mt.end(1))
            break
    if low is None:
        return None, None, unit
    if other is not None:
        unit, factor = other
        low, high = round(low * factor, 6), round(high * factor, 6)
    elif unit in _CR_PER_UNIT:
        factor = _CR_PER_UNIT[unit]
        low, high, unit = low * factor, (high * factor if high is not None else None), "inr_cr"
    if low == high:
        if _LOWER_ONLY.search(text):
            high = None
        elif _UPPER_ONLY.search(text):
            low = None
    return low, high, unit


def numbers_supported(target_text: str, quote: str) -> bool:
    """Every number of the target must also be in the verbatim quote."""
    q = set(numbers_in(normalize_text(quote)))
    return all(tok in q for tok in numbers_in(normalize_text(target_text)))


# --------------------------------------------------------------------------- period words

_WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "a": 1, "an": 1, "couple of": 2,
            "next": 1}
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def _year(tok: str) -> int:
    y = int(tok)
    return y + 2000 if y < 100 else y


def _count(tok: str) -> int | None:
    tok = tok.strip().lower()
    if tok.isdigit():
        return int(tok)
    return _WORDNUM.get(tok)


def _q_after(d: date, n: int, fy_end_month: int) -> date:
    """End of the n-th fiscal quarter after the quarter that contains ``d``."""
    fy, q = fiscal_year(d, fy_end_month), fiscal_quarter(d, fy_end_month)
    idx = fy * 4 + (q - 1) + n
    return quarter_end(idx // 4, idx % 4 + 1, fy_end_month)


def parse_due_period(text: str | None, made_on: date | None, fy_end_month: int = 3) -> date | None:
    """Last day of the period that period words point to, or None when they give no period.

    ``made_on`` is the date of the call/presentation; relative words ("next year", "H2",
    "next two quarters") count from it. The current fiscal year is the year of the quarter
    in which the call takes place (calls happen after the quarter they discuss).
    """
    if not text:
        return None
    t = " " + re.sub(r"\s+", " ", text.lower().replace("’", "'")) + " "
    # "H2 FY2026-27" is the year that ends in 2027
    t = re.sub(r"\b(fy\s*'?)(20\d{2}|\d{2})\s*[-/–]\s*(\d{2,4})\b",
               lambda x: f"fy{x.group(3)}" if _year(x.group(3)) == _year(x.group(2)) + 1 else x.group(0), t)
    ref = made_on
    cur_fy = fiscal_year(made_on, fy_end_month) if made_on else None

    # Q3 FY27 / Q3FY2027 / 3QFY27
    mt = re.search(r"\bq([1-4])\s*'?\s*fy\s*'?(\d{2,4})\b|\b([1-4])q\s*fy\s*'?(\d{2,4})\b", t)
    if mt:
        q, y = (mt.group(1), mt.group(2)) if mt.group(1) else (mt.group(3), mt.group(4))
        return quarter_end(_year(y), int(q), fy_end_month)
    # H1 / H2 FY27
    mt = re.search(r"\bh([12])\s*'?\s*fy\s*'?(\d{2,4})\b|\b([12])h\s*fy\s*'?(\d{2,4})\b", t)
    if mt:
        h, y = (mt.group(1), mt.group(2)) if mt.group(1) else (mt.group(3), mt.group(4))
        return quarter_end(_year(y), 2 if h == "1" else 4, fy_end_month)
    # FY2026-27 / FY 26-27 / 2026-27
    for mt in re.finditer(r"\b(fy\s*'?)?(20\d{2}|\d{2})\s*[-/–]\s*(\d{2,4})\b", t):
        if not mt.group(1) and len(mt.group(2)) != 4:
            continue
        a, b = _year(mt.group(2)), _year(mt.group(3))
        if b == a + 1:
            return fiscal_year_end(b, fy_end_month)
    # FY27 / FY2027 / FY'27
    mt = re.search(r"\bfy\s*'?(\d{2,4})\b", t)
    if mt:
        return fiscal_year_end(_year(mt.group(1)), fy_end_month)
    # Q4 / H2 without a year: current fiscal year (or the next one when already past)
    if ref is not None and cur_fy is not None:
        mt = re.search(r"\b(?:q([1-4])|([1-4])q|(first|second|third|fourth) quarter)\b", t)
        if mt and not re.search(r"\b(next|coming|following)\s+(\w+\s+)?quarters?\b", t):
            word = mt.group(3)
            q = int(mt.group(1) or mt.group(2) or {"first": 1, "second": 2, "third": 3, "fourth": 4}[word])
            qe = quarter_end(cur_fy, q, fy_end_month)
            return qe if qe > previous_quarter_end(ref, fy_end_month) else quarter_end(cur_fy + 1, q, fy_end_month)
        mt = re.search(r"\b(?:h([12])|([12])h|(first|second) half)\b", t)
        if mt:
            h = int(mt.group(1) or mt.group(2) or (1 if mt.group(3) == "first" else 2))
            he = quarter_end(cur_fy, 2 if h == 1 else 4, fy_end_month)
            return he if he > previous_quarter_end(ref, fy_end_month) else quarter_end(cur_fy + 1, 2 if h == 1 else 4,
                                                                                       fy_end_month)
        # next N quarters / next quarter
        mt = re.search(r"\b(?:next|coming|following)\s+(\d+|one|two|three|four|five|six|couple of)?\s*quarters?\b", t)
        if mt:
            n = _count(mt.group(1) or "1") or 1
            return _q_after(previous_quarter_end(ref, fy_end_month), n, fy_end_month)
        # in N years / next N years / over the next N years / N-M years (take the upper end)
        mt = re.search(r"\b(?:next|coming|in|within|over the next|over)\s+(?:\d+\s*(?:-|to)\s*)?(\d+|one|two|three|four|five|"
                       r"a|couple of)\s+years?\b", t)
        if mt:
            n = _count(mt.group(1)) or 1
            return fiscal_year_end(cur_fy + n, fy_end_month)
        mt = re.search(r"\b(\d+)\s*(?:-|to)\s*(\d+)\s+years?\b", t)
        if mt:
            return fiscal_year_end(cur_fy + int(mt.group(2)), fy_end_month)
        if re.search(r"\b(next|coming) (financial |fiscal )?year\b|\bnext fiscal\b", t):
            return fiscal_year_end(cur_fy + 1, fy_end_month)
        if re.search(r"\b(this|current|the) (financial |fiscal )?year\b|\bthis fiscal\b|\bcurrent fiscal\b"
                     r"|\bby (the )?(end of the )?year\b|\byear[- ]end\b", t):
            return fiscal_year_end(cur_fy, fy_end_month)
    # by March 2027 / December 2026 / Dec'26
    mt = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*'?,?\s*(\d{2,4})\b", t)
    if mt:
        return month_end(_year(mt.group(2)), _MONTHS[mt.group(1)])
    # calendar year: "by 2027", "in 2026" -> fiscal year that ends in that year's March (Indian usage)
    mt = re.search(r"\b(?:by|in|during|till|until|before)\s+(?:the end of\s+)?(?:calendar year\s+)?(20\d{2})\b", t)
    if mt:
        y = int(mt.group(1))
        return month_end(y, 12) if "calendar" in t else fiscal_year_end(y, fy_end_month)
    return None


# --------------------------------------------------------------------------- speaker

_SPEAKER = re.compile(r"^\s*([A-Z][A-Za-z.'\- ]{2,60}?)\s*[:–-]\s", re.M)


def speaker_before(page_text: str, quote: str) -> str | None:
    """Name on the nearest ``Name:`` line above the quote on the page."""
    if not page_text or not quote:
        return None
    probe = quote.strip()[:40]
    pos = page_text.find(probe)
    if pos < 0:
        al = fuzz.partial_ratio_alignment(normalize_text(probe), page_text.lower())
        pos = al.dest_start if al and al.score >= 85 else len(page_text)
    found = None
    for mt in _SPEAKER.finditer(page_text[:pos]):
        name = mt.group(1).strip()
        if 1 <= len(name.split()) <= 6 and not name.lower().startswith(("note", "page", "source")):
            found = name
    return found


# --------------------------------------------------------------------------- facts -> GuidanceRecord


def to_guidance_records(
    result: ExtractionResult, inp: ExtractionInput, made_on: date | None = None, fy_end_month: int = 3
) -> list[GuidanceRecord]:
    """Validated guidance facts -> ``GuidanceRecord`` (numbers and due period parsed by code)."""
    made_on = made_on or inp.period_end
    out: list[GuidanceRecord] = []
    for f in result.facts:
        if not f.validated:
            continue
        out.append(fact_to_guidance(f, inp, made_on, fy_end_month))
    return out


def fact_to_guidance(
    f: ExtractedFactRecord, inp: ExtractionInput, made_on: date | None, fy_end_month: int = 3
) -> GuidanceRecord:
    v = f.value
    metric = v.get("metric") if v.get("metric") in METRICS else (f.key if f.key in METRICS else "other")
    target = str(v.get("target_text") or "").strip()
    low, high, unit = parse_target(target)
    if (low is not None or high is not None) and not numbers_supported(target, f.evidence.quote):
        low = high = None  # a number that is not in the quote is not trusted
    due = parse_due_period(v.get("period_text"), made_on, fy_end_month) or parse_due_period(
        f.evidence.quote, made_on, fy_end_month
    )
    if due is not None and made_on is not None and due < made_on:
        due = None  # "in line with FY26": a past period is a comparison, not the date of the promise
    speaker = v.get("speaker")
    if not speaker and f.evidence.page and inp.pages and 1 <= f.evidence.page <= len(inp.pages):
        speaker = speaker_before(inp.pages[f.evidence.page - 1], f.evidence.quote)
    return GuidanceRecord(
        made_on=made_on, speaker=(speaker or None) and str(speaker)[:255], metric=metric, target_text=target[:2000],
        target_low=low, target_high=high, unit=unit, due_period_end=due,
        evidence=Evidence(quote=f.evidence.quote, page=f.evidence.page), model=f.model, prompt_version=f.prompt_version,
    )


# --------------------------------------------------------------------------- persistence

SIMILAR_TARGET = 80.0


def same_guidance(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Same promise: same metric and due period, and the same numbers or a similar target text."""
    if a["metric"] != b["metric"] or a.get("due_period_end") != b.get("due_period_end"):
        return False
    nums_a, nums_b = (a.get("target_low"), a.get("target_high")), (b.get("target_low"), b.get("target_high"))
    if any(x is not None for x in nums_a) and nums_a == nums_b and a.get("unit") == b.get("unit"):
        return True
    return fuzz.token_set_ratio(normalize_text(a["target_text"]), normalize_text(b["target_text"])) >= SIMILAR_TARGET


def save_guidance(
    session: Session, company_id: int, document_id: int, records: Sequence[GuidanceRecord]
) -> dict[str, int]:
    """Write guidance of one document. Idempotent: rows and repeat marks of this document are replaced.

    Returns ``{"new": n, "repeated": n}``.
    """
    session.execute(
        delete(m.Guidance).where(m.Guidance.company_id == company_id, m.Guidance.made_in_document_id == document_id)
    )
    existing = list(
        session.scalars(select(m.Guidance).where(m.Guidance.company_id == company_id).order_by(m.Guidance.made_on))
    )
    for row in existing:  # forget repeat marks of this document (they are rebuilt below)
        rep = (row.resolution or {}).get("repeated_in") or []
        kept = [r for r in rep if r.get("document_id") != document_id]
        if len(kept) != len(rep):
            row.resolution = {**(row.resolution or {}), "repeated_in": kept}
    new = repeated = 0
    batch: list[m.Guidance] = []
    for rec in records:
        data = {
            "metric": rec.metric, "target_text": rec.target_text, "target_low": rec.target_low,
            "target_high": rec.target_high, "unit": rec.unit, "due_period_end": rec.due_period_end,
        }
        twin = next((g for g in batch if same_guidance(_row_dict(g), data)), None)
        if twin is not None:
            continue  # the same promise twice in one document
        earlier = next(
            (g for g in existing if same_guidance(_row_dict(g), data) and (g.made_on or date.min) <= (rec.made_on or date.max)),
            None,
        )
        if earlier is not None:
            rep = list((earlier.resolution or {}).get("repeated_in") or [])
            rep.append({"document_id": document_id, "made_on": rec.made_on.isoformat() if rec.made_on else None,
                        "quote": rec.evidence.quote, "page": rec.evidence.page})
            earlier.resolution = {**(earlier.resolution or {}), "repeated_in": rep}
            repeated += 1
            continue
        row = m.Guidance(
            company_id=company_id, made_in_document_id=document_id, made_on=rec.made_on, speaker=rec.speaker,
            metric=rec.metric[:96], target_text=rec.target_text, target_low=rec.target_low, target_high=rec.target_high,
            unit=rec.unit, due_period_end=rec.due_period_end, quote=rec.evidence.quote, page=rec.evidence.page,
            status="pending", resolution={}, model=rec.model[:96], prompt_version=rec.prompt_version[:32],
        )
        session.add(row)
        batch.append(row)
        new += 1
    session.flush()
    return {"new": new, "repeated": repeated}


def _row_dict(g: m.Guidance) -> dict[str, Any]:
    return {"metric": g.metric, "target_text": g.target_text, "target_low": g.target_low,
            "target_high": g.target_high, "unit": g.unit, "due_period_end": g.due_period_end}


def call_date(published_at: Any, period_end: date | None) -> date | None:
    """Date of a call: the publication date, else the quarter end + 45 days estimate."""
    if published_at is not None:
        return published_at.date() if hasattr(published_at, "date") else published_at
    return add_months(period_end, 1) if period_end else None
