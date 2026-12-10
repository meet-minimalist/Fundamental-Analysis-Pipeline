"""Parse credit-rating text from any Indian rating agency (CRA) or exchange announcement.

``parse_rating_text("CRISIL A+/Stable")`` -> ParsedRating(agency="CRISIL", rating="CRISIL A+", grade="A+",
scale="long", outlook="Stable", ...). Works for CRISIL, ICRA, CARE, India Ratings (IND), Acuite,
Infomerics (IVR) and Brickwork (BWR) symbols, also inside longer sentences, so the exchange
announcement collector can reuse it for Reg 30 rating disclosures.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# agency prefix as written -> canonical prefix
_AGENCY_PREFIX = {
    "crisil": "CRISIL", "[icra]": "ICRA", "icra": "ICRA", "care": "CARE", "ind": "IND",
    "acuite": "ACUITE", "acuité": "ACUITE", "ivr": "IVR", "bwr": "BWR",
}
AGENCY_NAMES = {
    "CRISIL": "CRISIL", "ICRA": "ICRA", "CARE": "CARE", "IND": "India Ratings",
    "ACUITE": "Acuite", "IVR": "Infomerics", "BWR": "Brickwork",
}

LONG_GRADES = ["AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-", "BB+", "BB", "BB-",
               "B+", "B", "B-", "C+", "C", "C-", "D"]
SHORT_GRADES = ["A1+", "A1", "A2+", "A2", "A3+", "A3", "A4+", "A4", "D"]

_RATING_RE = re.compile(
    r"(?<![A-Za-z])(?P<prov>Provisional\s+)?(?P<agency>\[ICRA\]|CRISIL|Crisil|ICRA|CARE|IND|ACUIT[EÉ]|Acuit[eé]|IVR|BWR)"
    r"\s*(?:PP-MLD\s*)?"
    r"(?P<grade>A[1-4]\+?|AAA|AA[+-]?|A[+-]?|BBB[+-]?|BB[+-]?|B[+-]?|C[+-]?|D)"
    r"(?![A-Za-z0-9])(?P<suffix>\s*\((?:CE|SO|FD|SM)\))?",
)
_OUTLOOK_RE = re.compile(r"\b(Stable|Positive|Negative|Developing)\b", re.I)
_WATCH_RE = re.compile(
    r"(?:rating\s+|credit\s+)?watch\s+(?:with\s+)?(negative|positive|developing)(?:\s+implications?)?"
    r"|\bRW([NPD])\b",
    re.I,
)
_INC_RE = re.compile(
    r"issuer\s+not\s+co-?\s?operating|issuer\s+non[\s-]?co-?\s?operating|non[\s-]?co-?\s?operati(?:ng|ve|on)"
    r"|issuer\s+did\s+not\s+co-?\s?operate|\bINC\b",
    re.I,
)
_ACTIONS = [  # first match wins (order matters)
    ("withdrawn", re.compile(r"\bwithdra(?:wn|wal)\b", re.I)),
    ("suspended", re.compile(r"\bsuspend(?:ed|s)?\b", re.I)),
    ("upgraded", re.compile(r"\bupgrad(?:ed|e)\b", re.I)),
    ("downgraded", re.compile(r"\bdowngrad(?:ed|e)\b", re.I)),
    ("reaffirmed", re.compile(r"\breaffirm(?:ed|s)?\b|\bre-affirmed\b|\bconfirmed\b(?!\s+as\s+final)", re.I)),
    ("assigned", re.compile(r"\bassign(?:ed|s)?\b|\bconfirmed\s+as\s+final\b|\bnew\s+rating\b", re.I)),
    ("revised", re.compile(r"\brevised\b|\bmigrated\b|\bmoved\s+to\b", re.I)),
]
_WATCH_WORDS = {"N": "Negative", "P": "Positive", "D": "Developing"}


@dataclass
class RatingSymbol:
    agency: str  # canonical prefix: CRISIL | ICRA | CARE | IND | ACUITE | IVR | BWR
    grade: str  # "A+", "A1+", "D"
    scale: str  # long | short
    suffix: str = ""  # "(CE)", "(SO)"
    provisional: bool = False

    @property
    def symbol(self) -> str:
        sym = f"{self.agency} {self.grade}" + (f" {self.suffix}" if self.suffix else "")
        return ("Provisional " + sym) if self.provisional else sym


@dataclass
class ParsedRating:
    agency: str | None = None  # display name: CRISIL, ICRA, CARE, India Ratings, Acuite, Infomerics, Brickwork
    rating: str | None = None  # main (long-term if any) normalised symbol, e.g. "CRISIL A+"
    grade: str | None = None
    scale: str | None = None
    outlook: str | None = None
    watch: str | None = None  # Negative | Positive | Developing
    action: str = "other"  # assigned|upgraded|downgraded|reaffirmed|withdrawn|suspended|other
    issuer_not_cooperating: bool = False
    is_default: bool = False
    symbols: list[RatingSymbol] = field(default_factory=list)

    @property
    def short_term(self) -> str | None:
        return next((s.symbol for s in self.symbols if s.scale == "short"), None)


def _scale(grade: str) -> str:
    return "short" if re.fullmatch(r"A[1-4]\+?", grade) else "long"


def rating_rank(grade: str | None) -> int | None:
    """Position on its scale (0 = best). None if unknown."""
    if not grade:
        return None
    grade = grade.strip().upper()
    scale = SHORT_GRADES if _scale(grade) == "short" else LONG_GRADES
    return scale.index(grade) if grade in scale else None


def find_rating_symbols(text: str) -> list[RatingSymbol]:
    out = []
    for m in _RATING_RE.finditer(text or ""):
        agency = _AGENCY_PREFIX.get(m.group("agency").lower().replace("é", "e"), m.group("agency").upper())
        if agency == "ACUITÉ":
            agency = "ACUITE"
        grade = m.group("grade")
        out.append(RatingSymbol(agency, grade, _scale(grade), (m.group("suffix") or "").strip().upper(),
                                bool(m.group("prov"))))
    return out


def detect_action(text: str, symbols: list[RatingSymbol] | None = None) -> str:
    text = text or ""
    for name, rx in _ACTIONS:
        if rx.search(text):
            if name != "revised":
                return name
            return _direction(text, symbols or find_rating_symbols(text))
    return "other"


def _direction(text: str, symbols: list[RatingSymbol]) -> str:
    """'revised to X from Y' -> upgraded/downgraded by comparing ranks."""
    m = re.search(r"revised\s+(?:to\s+)?(.*?)\s+from\s+(.*)", text, re.I | re.S)
    if m:
        new, old = find_rating_symbols(m.group(1)), find_rating_symbols(m.group(2))
        if new and old:
            rn, ro = rating_rank(new[0].grade), rating_rank(old[0].grade)
            if rn is not None and ro is not None and rn != ro:
                return "upgraded" if rn < ro else "downgraded"
    return "other"


def parse_rating_text(text: str) -> ParsedRating:
    """Parse one rating text (symbol line, heading or sentence)."""
    text = (text or "").replace("’", "'").replace("‘", "'")
    symbols = find_rating_symbols(text)
    res = ParsedRating(symbols=symbols)
    if symbols:
        main = next((s for s in symbols if s.scale == "long"), symbols[0])
        res.agency = AGENCY_NAMES.get(main.agency, main.agency)
        res.rating, res.grade, res.scale = main.symbol, main.grade, main.scale
        res.is_default = any(s.grade == "D" for s in symbols)
    wm = _WATCH_RE.search(text)
    if wm:
        res.watch = (wm.group(1) or _WATCH_WORDS.get((wm.group(2) or "").upper(), "")).capitalize() or None
    # outlook: a word after the symbol, not part of a watch phrase
    scan = _WATCH_RE.sub(" ", text)
    om = _OUTLOOK_RE.search(scan)
    if om and (symbols or re.search(r"outlook", text, re.I)):
        res.outlook = om.group(1).capitalize()
    res.issuer_not_cooperating = bool(_INC_RE.search(text))
    res.action = detect_action(text, symbols)
    return res


def parse_rating_actions(text: str) -> list[ParsedRating]:
    """Split a longer text (rating table, announcement) into one ParsedRating per rating line."""
    parts = [p for p in re.split(r"\n|;\s*(?=[A-Z][a-z]+\s+Term)|\|\s*(?=Long|Short)", text or "") if p.strip()]
    out = [parse_rating_text(p) for p in parts]
    return [p for p in out if p.rating]
