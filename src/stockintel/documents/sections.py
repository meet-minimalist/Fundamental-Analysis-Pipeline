"""Annual-report section splitter.

``split_sections(pages)`` returns ``SectionRecord`` items (1-based page ranges + confidence).
Section types (``SectionType``; types with a basis get a ``_standalone`` / ``_consolidated``
suffix, for example ``auditor_report_consolidated`` or ``note_segment_standalone``)::

    directors_report  mdna  corporate_governance  brsr  agm_notice  director_profiles
    auditor_report_*  kam_*  caro_*  ifc_report_*
    balance_sheet_*  profit_loss_*  changes_in_equity_*  cash_flow_*  notes_*
    note_segment_*  note_related_party_*  note_contingent_liabilities_*
    note_borrowings_*  note_employee_benefits_*

Sections can nest (KAM and CARO inside the auditor's report, note sub-sections inside notes,
director profiles inside the AGM notice).

How it works (rules only, no LLM):

1. Page lines are normalised. Heading patterns find section headings anywhere on a page
   (annual reports are often two-page spreads, so a heading can sit in the middle of a page).
2. Running headers / footers (a heading text that repeats on several pages, for example
   "Directors' Report (Contd.)") are the strongest signal.
3. A heading that is a sub-heading inside another section ("Corporate Governance" inside the
   Directors' Report) is rejected when the text around it refers to another report or when
   the running header of the current section continues on the next pages.
4. The table of contents (printed page numbers) is mapped to PDF pages with the page numbers
   printed in headers/footers (also for two-page spreads). It confirms headings and adds
   sections that headings did not find.
5. Financial statements need content cues ("Total assets", "operating activities", ...).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from stockintel.core.contracts import ParsedDocument, SectionRecord


class SectionType(StrEnum):
    DIRECTORS_REPORT = "directors_report"
    MDNA = "mdna"
    CORPORATE_GOVERNANCE = "corporate_governance"
    BRSR = "brsr"
    AUDITOR_REPORT = "auditor_report"
    KAM = "kam"
    CARO = "caro"
    IFC_REPORT = "ifc_report"
    BALANCE_SHEET = "balance_sheet"
    PROFIT_LOSS = "profit_loss"
    CHANGES_IN_EQUITY = "changes_in_equity"
    CASH_FLOW = "cash_flow"
    NOTES = "notes"
    NOTE_SEGMENT = "note_segment"
    NOTE_RELATED_PARTY = "note_related_party"
    NOTE_CONTINGENT = "note_contingent_liabilities"
    NOTE_BORROWINGS = "note_borrowings"
    NOTE_EMPLOYEE_BENEFITS = "note_employee_benefits"
    AGM_NOTICE = "agm_notice"
    DIRECTOR_PROFILES = "director_profiles"


STANDALONE, CONSOLIDATED = "standalone", "consolidated"

BASIS_TYPES = {
    SectionType.AUDITOR_REPORT,
    SectionType.KAM,
    SectionType.CARO,
    SectionType.IFC_REPORT,
    SectionType.BALANCE_SHEET,
    SectionType.PROFIT_LOSS,
    SectionType.CHANGES_IN_EQUITY,
    SectionType.CASH_FLOW,
    SectionType.NOTES,
    SectionType.NOTE_SEGMENT,
    SectionType.NOTE_RELATED_PARTY,
    SectionType.NOTE_CONTINGENT,
    SectionType.NOTE_BORROWINGS,
    SectionType.NOTE_EMPLOYEE_BENEFITS,
}

# Top-level types: each new start ends the previous top-level section.
LEVEL1 = (
    SectionType.DIRECTORS_REPORT,
    SectionType.MDNA,
    SectionType.CORPORATE_GOVERNANCE,
    SectionType.BRSR,
    SectionType.AUDITOR_REPORT,
    SectionType.BALANCE_SHEET,
    SectionType.PROFIT_LOSS,
    SectionType.CHANGES_IN_EQUITY,
    SectionType.CASH_FLOW,
    SectionType.NOTES,
    SectionType.AGM_NOTICE,
)
STATEMENTS = (
    SectionType.BALANCE_SHEET,
    SectionType.PROFIT_LOSS,
    SectionType.CHANGES_IN_EQUITY,
    SectionType.CASH_FLOW,
)
NOTE_SUBTYPES = (
    SectionType.NOTE_SEGMENT,
    SectionType.NOTE_RELATED_PARTY,
    SectionType.NOTE_CONTINGENT,
    SectionType.NOTE_BORROWINGS,
    SectionType.NOTE_EMPLOYEE_BENEFITS,
)


def make_type(base: str, basis: str | None) -> str:
    return f"{base}_{basis}" if base in BASIS_TYPES and basis else str(base)


def section_base(section_type: str) -> str:
    """``kam_consolidated`` -> ``kam``."""
    for suffix in (f"_{STANDALONE}", f"_{CONSOLIDATED}"):
        if section_type.endswith(suffix):
            return section_type[: -len(suffix)]
    return section_type


def section_basis(section_type: str) -> str | None:
    for b in (STANDALONE, CONSOLIDATED):
        if section_type.endswith(f"_{b}"):
            return b
    return None


# --------------------------------------------------------------------------- normalisation

_CHARS = str.maketrans(
    {
        "‘": "'", "’": "'", "‛": "'", "′": "'", "`": "'", "´": "'",
        "“": '"', "”": '"', "„": '"',
        "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
        "­": "", " ": " ", "•": " ", "●": " ", "": " ", "▪": " ",
        "\t": " ",
    }
)
_CONTD = re.compile(r"\s*[\[(]?\s*(contd|cont|continued)\s*\.?\s*[\])]?\s*\.?$")


def hnorm(line: str) -> str:
    """Normalise a line for heading matching (lower case, plain quotes/dashes, no 'contd.')."""
    s = unicodedata.normalize("NFKC", line).translate(_CHARS).lower()
    s = re.sub(r"\s+", " ", s).strip(" :-|.;,*\"'")
    s = _CONTD.sub("", s).strip(" :-|.;,")
    return s


def _is_contd(line: str) -> bool:
    return bool(re.search(r"\(\s*(contd|cont|continued)\s*\.?\s*\)|\bcontd\.?\s*$", line, re.I))


# --------------------------------------------------------------------------- patterns

_APOS = r"(?:'s|s'|s|')?"
_BASIS = r"(?:(standalone|consolidated)\s+)?"
_FOR = r"(?:\s+(?:for|as\s+at|as\s+on)\b.*)?"

HEADINGS: dict[str, list[tuple[re.Pattern[str], float]]] = {
    # base -> [(pattern (fullmatch on hnorm line), strength)]
    SectionType.DIRECTORS_REPORT: [
        (re.compile(rf"(?:the\s+)?(?:board|director){_APOS}\s*report(?:\s+(?:for|to)\b.*)?"), 2.0),
        (re.compile(r"report\s+of\s+the\s+(?:board\s+of\s+)?directors(?:\s+.*)?"), 2.0),
        (re.compile(rf"board\s+of\s+directors{_APOS}\s+report"), 2.0),
    ],
    SectionType.MDNA: [
        (re.compile(rf"management{_APOS}\s+discussion\s*(?:and|&)?\s*analysis(?:\s+report)?(?:\s*\(md\s*&\s*a\))?"), 2.0),
    ],
    SectionType.CORPORATE_GOVERNANCE: [
        (re.compile(r"(?:report\s+on\s+corporate\s+governance|corporate\s+governance\s+report)(?:\s+for\b.*)?"), 2.0),
        (re.compile(r"corporate\s+governance"), 1.0),
    ],
    SectionType.BRSR: [
        (re.compile(r"business\s+responsibility\s*(?:and|&)\s*sustainability\s+report(?:ing)?(?:\s*\(brsr\))?(?:\s+for\b.*)?"), 2.0),
        (re.compile(r"business\s+responsibility\s+report(?:\s*\(brr\))?"), 2.0),
    ],
    SectionType.AUDITOR_REPORT: [
        (
            re.compile(
                rf"independent\s+auditor{_APOS}\s+report(?:\s+on\s+(?:the\s+)?(?:audit\s+of\s+(?:the\s+)?)?{_BASIS}financial\s+statements?)?(?:\s+to\s+the\s+members\b.*)?"
            ),
            2.0,
        ),
        (re.compile(rf"auditor{_APOS}\s+report(?:\s+to\s+the\s+members\b.*)?"), 1.0),
        (re.compile(r"report\s+on\s+the\s+audit\s+of\s+(?:the\s+)?(?:standalone|consolidated)(?:\s+(?:ind\s*as\s+)?financial(?:\s+statements?)?)?"), 2.0),
    ],
    SectionType.BALANCE_SHEET: [(re.compile(rf"{_BASIS}balance\s+sheet{_FOR}"), 2.0)],
    SectionType.PROFIT_LOSS: [
        (re.compile(rf"{_BASIS}statement\s+of\s+{_BASIS}profit\s*(?:and|&)\s*loss(?:\s+account)?{_FOR}"), 2.0),
        (re.compile(rf"{_BASIS}profit\s*(?:and|&)\s*loss\s+(?:account|statement){_FOR}"), 2.0),
    ],
    SectionType.CHANGES_IN_EQUITY: [
        (re.compile(rf"{_BASIS}statement\s+of\s+changes\s+in\s+(?:shareholders'?\s+)?equity{_FOR}"), 2.0),
    ],
    SectionType.CASH_FLOW: [
        (re.compile(rf"{_BASIS}(?:statement\s+of\s+cash\s*flows?|cash\s*flows?\s+statement){_FOR}"), 2.0),
    ],
    SectionType.NOTES: [
        (
            re.compile(
                rf"notes?\s+(?:forming\s+(?:an\s+integral\s+)?part\s+(?:of|to)|to|on|annexed\s+to(?:\s+and\s+forming\s+(?:an\s+integral\s+)?part\s+of)?)\s+(?:the\s+)?{_BASIS}(?:ind\s*as\s+)?financial\s+statements?(?:\s+(?:for|as\s+at)\b.*)?"
            ),
            2.0,
        ),
    ],
    SectionType.AGM_NOTICE: [
        (re.compile(r"notice\s+of\s+(?:the\s+)?(?:\S+\s+){0,3}annual\s+general\s+meeting(?:\s+.*)?"), 2.0),
        (re.compile(r"notice\s+is\s+hereby\s+given\s+that\s+(?:the\s+)?\S+\s+annual\s+general(?:\s+.*)?"), 2.0),
        (re.compile(r"notice"), 1.0),
    ],
}

_DR_ANNEXURE = re.compile(rf"annexure\b.{{0,24}}\bto\s+(?:the\s+)?(?:board|director){_APOS}\s*report.*")
_AUDITOR_ANNEXURE = re.compile(
    rf"annexure\b.{{0,24}}\b(?:to|of|referred\s+to\s+in)\s+(?:(?:the|our)\s+)?independent\s+auditor{_APOS}\s+report.*"
    rf"|annexure\s*['\"]?[a-z0-9]{{0,3}}['\"]?\s*(?:to|of)\s+(?:the\s+)?auditor{_APOS}\s+report.*"
)
_NOTES_BEGIN = re.compile(r"corporate information|reporting entity|accounting polic|general information")
_STATEMENT_FOOT = re.compile(r"accompanying notes|as per our (?:attached )?report of even date")
_SENTENCE = re.compile(r",\s*(?:and\s+)?the\b|\band\s+the\b")
_FS_BLOCK = re.compile(r"(standalone|consolidated)\s+financial(?:\s+statements?|s)?(?:\s+for\b.*)?")
_KAM = re.compile(r"key\s+audit\s+matters?(?:\s+.*)?")
_KAM_END = re.compile(
    r"(?:information\s+other\s+than\s+the\b.*|other\s+information(?:\s+.*)?"
    rf"|(?:responsibilit(?:y|ies)\s+of\s+(?:the\s+)?management\b.*)"
    rf"|(?:management{_APOS}|board\s+of\s+directors{_APOS}|the\s+board{_APOS})\s*(?:and\s+.{{0,60}})?responsibilit.*)"
)
_REFERS = re.compile(
    r"forms?\s+(?:an?\s+)?(?:integral\s+)?part|is\s+annexed|annexed\s+(?:as|to|herewith)|is\s+(?:given|provided|presented|included|attached)"
    r"|separate\s+(?:section|report)|appended|enclosed|is\s+set\s+out|are\s+set\s+out|pursuant\s+to\s+regulation"
    r"|as\s+required\s+(?:under|by)|has\s+been\s+(?:prepared|included)|refer\b"
)
_PROFILE = re.compile(
    r".*(?:details\s+of\s+(?:the\s+)?directors?\s+(?:seeking|proposed|being)\s+.{0,12}appoint"
    r"|brief\s+(?:profile|resume|details)s?\s+of\s+(?:the\s+)?directors?"
    r"|profiles?\s+of\s+(?:the\s+)?(?:board\s+of\s+)?directors"
    r"|information\s+.{0,40}regulation\s+36\s*\(3\)).*"
)
_BOARD_PROFILE = re.compile(r"(?:our\s+)?board\s+of\s+directors|our\s+board|board\s+members")

NOTE_PATTERNS: dict[str, re.Pattern[str]] = {
    SectionType.NOTE_SEGMENT: re.compile(
        r"(?:segment\s+(?:information|reporting|report|disclosures?|results?)|operating\s+segments?|segment\s+wise\s+.*"
        r"|disclosures?\s+.{0,30}ind\s*as\s*-?\s*108.*)"
    ),
    SectionType.NOTE_RELATED_PARTY: re.compile(
        r"(?:related\s+part(?:y|ies)\s+(?:disclosures?|transactions?|information|relationships?)(?:\s+.*)?"
        r"|disclosures?\s+(?:of|in\s+respect\s+of|for|on)\s+(?:transactions\s+with\s+)?related\s+part.*"
        r"|.*ind\s*as\s*-?\s*24\b.*)"
    ),
    SectionType.NOTE_CONTINGENT: re.compile(r"contingent\s+liabilit(?:y|ies)(?:\s+.*)?"),
    SectionType.NOTE_BORROWINGS: re.compile(
        r"(?:(?:non[\s-]*current|current|long[\s-]*term|short[\s-]*term)\s+)?borrowings(?:\s*\(.*\))?(?:\s*-\s*.*)?"
    ),
    SectionType.NOTE_EMPLOYEE_BENEFITS: re.compile(
        r"(?:employee\s+benefits?(?:\s+(?:obligations?|plans?|disclosures?))?"
        r"|(?:disclosures?|disclosure)\s+.{0,40}ind\s*as\s*-?\s*19.*|retirement\s+benefits?(?:\s+.*)?"
        r"|defined\s+benefit\s+plans?(?:\s+.*)?|post[\s-]employment\s+benefits?(?:\s+.*)?)"
    ),
}
NOTE_CUES: dict[str, tuple[str, ...]] = {
    SectionType.NOTE_SEGMENT: ("segment revenue", "operating segment", "ind as 108", "chief operating decision", "segment result", "reportable segment"),
    SectionType.NOTE_RELATED_PARTY: ("key management personnel", "ind as 24", "names of related parties", "nature of relationship", "subsidiar"),
    SectionType.NOTE_CONTINGENT: ("not acknowledged as debt", "claims against", "guarantee", "commitments", "disputed"),
    SectionType.NOTE_BORROWINGS: ("secured", "term loan", "repayment", "rate of interest", "interest rate", "working capital"),
    SectionType.NOTE_EMPLOYEE_BENEFITS: ("gratuity", "defined benefit", "ind as 19", "actuarial", "discount rate", "provident fund"),
}
_NOTE_NUM = re.compile(r"^(?:note\s*(?:no\.?)?\s*)?(\d{1,3})(?:\s*\.\s*(\d{1,2}))?(?:\s*\(?[a-z]{1,4}\)?)?\s*[.:)\-]?\s+(.*)$")

STATEMENT_CUES: dict[str, tuple[tuple[str, ...], ...]] = {
    # every group needs one hit
    SectionType.BALANCE_SHEET: (("total assets", "equity and liabilities", "capital and liabilities", "total equity"),),
    SectionType.PROFIT_LOSS: (
        ("revenue from operations", "total income", "income from operations", "interest earned", "interest income"),
        ("profit", "loss"),
    ),
    SectionType.CASH_FLOW: (("operating activities",), ("investing activities", "financing activities")),
    SectionType.CHANGES_IN_EQUITY: (("equity share capital", "other equity", "share capital", "reserves"),),
}
MIN_PAGES = {
    SectionType.BRSR: 3,
    SectionType.CORPORATE_GOVERNANCE: 3,
    SectionType.DIRECTORS_REPORT: 2,
    SectionType.MDNA: 2,
    SectionType.AGM_NOTICE: 2,
}


# --------------------------------------------------------------------------- page model


@dataclass
class _Line:
    idx: int
    text: str
    norm: str


@dataclass
class _Page:
    number: int
    lines: list[_Line]
    low: str  # whole page, normalised (for content cues)

    def top(self, idx: int, n: int = 5) -> bool:
        return idx < n

    def bottom(self, idx: int, n: int = 4) -> bool:
        return idx >= len(self.lines) - n


def _make_pages(texts: Sequence[str]) -> list[_Page]:
    pages = []
    for i, t in enumerate(texts, 1):
        raw = [ln.strip() for ln in (t or "").splitlines()]
        raw = [ln for ln in raw if ln]
        lines = [_Line(j, ln, hnorm(ln)) for j, ln in enumerate(raw)]
        low = " ".join(ln.norm for ln in lines)
        pages.append(_Page(i, lines, low))
    return pages


@dataclass
class _Event:
    page: int
    line: int
    n_lines: int
    base: str
    basis: str | None
    strength: float
    kind: str  # heading | running | toc
    text: str
    top: bool = False  # starts at the top of the page (previous section ends on the page before)
    confirmed: bool = False  # confirmed by the table of contents
    cue: bool = False
    first_label: bool = True  # first running label on its page (two-page spreads)

    @property
    def pos(self) -> float:
        return self.page + self.line / max(1, self.n_lines + 1)


def _match_heading(norm: str) -> tuple[str, float] | None:
    if not norm or len(norm) > 140:
        return None
    for base, pats in HEADINGS.items():
        for pat, strength in pats:
            if pat.fullmatch(norm):
                return base, strength
    return None


def _basis_in(text: str) -> str | None:
    if "consolidated" in text:
        return CONSOLIDATED
    if "standalone" in text or "stand-alone" in text or "stand alone" in text:
        return STANDALONE
    return None


def _near_basis(page: _Page, idx: int, after: int = 6) -> str | None:
    for ln in page.lines[idx : idx + after + 1]:
        b = _basis_in(ln.norm)
        if b:
            return b
    return None


def _has_cues(page: _Page | None, base: str) -> bool:
    if page is None:
        return False
    groups = STATEMENT_CUES.get(base)
    if not groups:
        return True
    return all(any(c in page.low for c in group) for group in groups)


def _refers_elsewhere(page: _Page, idx: int) -> bool:
    """A sub-heading whose next lines say 'forms part of this report' etc."""
    nxt = " ".join(ln.norm for ln in page.lines[idx + 1 : idx + 4])
    return bool(_REFERS.search(nxt))


# --------------------------------------------------------------------------- printed page numbers

_PNUM = re.compile(r"(?:page\s*)?(\d{1,3})")
_PNUM_SIDE = re.compile(r"(\d{1,3})\s*[|/]\s*\S.{2,80}|\S.{2,80}?[|/]\s*(\d{1,3})")


def printed_page_numbers(pages: Sequence[_Page]) -> dict[int, set[int]]:
    """Printed page numbers seen in the header/footer lines of each PDF page."""
    out: dict[int, set[int]] = {}
    for p in pages:
        cands: set[int] = set()
        zone = p.lines[:4] + p.lines[-5:]
        for ln in zone:
            t = ln.text.strip()
            m = _PNUM.fullmatch(t)
            if m:
                cands.add(int(m.group(1)))
                continue
            m2 = _PNUM_SIDE.fullmatch(t)
            if m2:
                cands.add(int(m2.group(1) or m2.group(2)))
        out[p.number] = {c for c in cands if 0 < c < 1000}
    return out


class PageMap:
    """Maps printed page numbers (from a table of contents) to PDF page numbers."""

    def __init__(self, pages: Sequence[_Page]):
        obs = printed_page_numbers(pages)
        votes: Counter[int] = Counter()
        nums = sorted(obs)
        for i in nums:
            for n in obs.get(i, ()):
                for m in obs.get(i + 1, ()):
                    if m - n in (1, 2):
                        votes[m - n] += 1
        self.slope = 2 if votes[2] > votes[1] * 1.2 and votes[2] >= 3 else 1
        a = self.slope
        valid: list[tuple[int, int]] = []
        for i in nums:
            for n in obs[i]:
                ok = False
                for j in range(max(1, i - 4), i + 5):
                    if j == i:
                        continue
                    for m in obs.get(j, ()):
                        d = m - n
                        exp = a * (j - i)
                        if d == exp or (a == 2 and abs(d - exp) == 1):
                            ok = True
                            break
                    if ok:
                        break
                if ok:
                    valid.append((i, n))
        self.obs = sorted(set(valid))
        self.page_count = len(pages)

    def to_pdf(self, printed: int) -> int | None:
        if not self.obs:
            return None
        exact = [i for i, n in self.obs if n == printed]
        if exact:
            return min(exact)
        below = [(i, n) for i, n in self.obs if n < printed]
        above = [(i, n) for i, n in self.obs if n > printed]
        if below and above:
            bi, bn = max(below, key=lambda o: (o[1], o[0]))
            ai, an = min(above, key=lambda o: (o[1], o[0]))
            if an == bn:
                return bi
            guess = bi + round((printed - bn) * (ai - bi) / (an - bn))
        elif below:
            bi, bn = max(below, key=lambda o: (o[1], o[0]))
            guess = bi + round((printed - bn) / self.slope)
        else:
            ai, an = min(above, key=lambda o: (o[1], o[0]))
            guess = ai - round((an - printed) / self.slope)
        return min(max(1, guess), self.page_count)


# --------------------------------------------------------------------------- table of contents


@dataclass
class TocEntry:
    title: str
    printed_page: int
    base: str | None
    basis: str | None
    pdf_page: int | None = None


_TOC_LINE = re.compile(r"^(?P<title>.*?[a-z].*?)[\s.…·_]*?[\s.…·_](?P<num>\d{1,3})(?:\s*-\s*\d{1,3})?$")
_TOC_LEAD = re.compile(r"^(?P<num>\d{1,3})(?:\s*-\s*\d{1,3})?\s+(?P<title>[a-z].*)$")
_TOC_NUM = re.compile(r"^\d{1,3}(?:\s*-\s*\d{1,3})?$")


def classify_title(title: str, group_basis: str | None = None) -> tuple[str | None, str | None]:
    """Map a table-of-contents title to (base type, basis)."""
    t = hnorm(title)
    t = re.sub(r"\s*\.{2,}.*$", "", t).strip()
    if not t or len(t) > 90:
        return None, None
    basis = _basis_in(t) or group_basis
    m = _FS_BLOCK.fullmatch(t)
    if m or t in ("standalone", "consolidated", "standalone financials", "consolidated financials"):
        return "fs_block", _basis_in(t)
    if re.fullmatch(rf"(?:independent\s+)?auditor{_APOS}\s+report(?:\s+.*)?", t):
        return SectionType.AUDITOR_REPORT, basis
    if t in ("financial statements", "financials") and group_basis:
        return SectionType.BALANCE_SHEET, group_basis
    if re.fullmatch(r"notes?\s+(?:to|forming\s+part\s+of)\s+(?:the\s+)?.*financial\s+statements?", t):
        return SectionType.NOTES, basis
    if re.fullmatch(r"(?:agm\s+)?notice(?:\s+of\s+(?:the\s+)?.*annual\s+general\s+meeting)?(?:\s+.*agm.*)?", t):
        return SectionType.AGM_NOTICE, None
    if re.fullmatch(r"(?:report\s+on\s+)?corporate\s+governance(?:\s+report)?", t):
        return SectionType.CORPORATE_GOVERNANCE, None
    if re.fullmatch(r"board\s+of\s+directors|our\s+board|board\s+profile", t):
        return SectionType.DIRECTOR_PROFILES, None
    hit = _match_heading(t)
    if hit and hit[0] not in (SectionType.AGM_NOTICE,):
        return hit[0], basis if hit[0] in BASIS_TYPES else None
    return None, None


def parse_toc(pages: Sequence[_Page], max_pages: int = 12) -> list[TocEntry]:
    """Find the contents page(s) among the first pages and read (title, printed page) entries."""
    best: list[TocEntry] = []
    for p in pages[:max_pages]:
        entries = _toc_entries(p)
        known = [e for e in entries if e.base]
        if len(known) >= 3 and len(known) > len([e for e in best if e.base]):
            best = entries
    return best


def _toc_entries(page: _Page) -> list[TocEntry]:
    toks: list[tuple[str, str, int | None]] = []
    for ln in page.lines:
        t = ln.norm
        if _TOC_NUM.fullmatch(t):
            toks.append(("num", "", int(re.match(r"\d+", t).group(0))))  # type: ignore[union-attr]
            continue
        m = _TOC_LINE.match(t)
        if m and len(m.group("title")) <= 90:
            toks.append(("entry", m.group("title").strip(" .-|"), int(m.group("num"))))
            continue
        m = _TOC_LEAD.match(t)
        if m and len(m.group("title")) <= 90:
            toks.append(("entry", m.group("title").strip(" .-|"), int(m.group("num"))))
            continue
        toks.append(("text", t, None))
    title_first = sum(1 for a, b in zip(toks, toks[1:], strict=False) if a[0] == "text" and b[0] == "num")
    num_first = sum(1 for a, b in zip(toks, toks[1:], strict=False) if a[0] == "num" and b[0] == "text")
    pairs: list[tuple[str, int, str]] = []  # (title, num, previous text)
    used: set[int] = set()
    for k, (kind, text, num) in enumerate(toks):
        prev_text = toks[k - 1][1] if k > 0 and toks[k - 1][0] == "text" else ""
        if kind == "entry" and num is not None:
            pairs.append((text, num, prev_text))
        elif kind == "text":
            if title_first >= num_first and k + 1 < len(toks) and toks[k + 1][0] == "num" and k + 1 not in used:
                pairs.append((text, toks[k + 1][2] or 0, prev_text))
                used.add(k + 1)
            elif num_first > title_first and k > 0 and toks[k - 1][0] == "num" and k - 1 not in used:
                pairs.append((text, toks[k - 1][2] or 0, ""))
                used.add(k - 1)
    entries: list[TocEntry] = []
    group_basis: str | None = None
    texts = [t for kind, t, _ in toks if kind == "text"]
    for title, num, prev in pairs:
        # group lines ("Standalone", "Consolidated") set the basis of the next entries
        idx = texts.index(title) if title in texts else -1
        if idx > 0:
            for back in texts[max(0, idx - 2) : idx][::-1]:
                b = _basis_in(back)
                if b and len(back) < 40:
                    group_basis = b
                    break
        base, basis = classify_title(title, group_basis)
        if base is None and prev:
            base, basis = classify_title(f"{prev} {title}", group_basis)
            if base is not None:
                title = f"{prev} {title}"
        if base == "fs_block":
            group_basis = basis
        entries.append(TocEntry(title=title, printed_page=num, base=base, basis=basis))
    return entries


# --------------------------------------------------------------------------- events


def _heading_events(pages: Sequence[_Page], skip_pages: set[int] | None = None) -> list[_Event]:
    events: list[_Event] = []
    for p in pages:
        if skip_pages and p.number in skip_pages:
            continue
        n = len(p.lines)
        for ln in p.lines:
            if len(ln.norm) > 140 or not ln.norm:
                continue
            if _DR_ANNEXURE.fullmatch(ln.norm):
                # "Annexure - E to Board's Report" followed by a real heading = that heading's wrapper
                following = [_match_heading(x.norm) for x in p.lines[ln.idx + 1 : ln.idx + 4]]
                if any(f and f[1] >= 2 and f[0] != SectionType.DIRECTORS_REPORT for f in following):
                    continue
                events.append(_Event(p.number, ln.idx, n, SectionType.DIRECTORS_REPORT, None, 1.5, "annexure", ln.text))
                continue
            hit = _match_heading(ln.norm)
            if not hit:
                continue
            base, strength = hit
            basis = None
            if base in BASIS_TYPES:
                basis = _basis_in(ln.norm)
                if basis is None and base == SectionType.AUDITOR_REPORT:
                    m_aud = re.search(r"audit of the (standalone|consolidated)|accompanying (standalone|consolidated)", p.low)
                    basis = (m_aud.group(1) or m_aud.group(2)) if m_aud else None
                elif basis is None and base == SectionType.NOTES:
                    basis = _near_basis(p, ln.idx, 8)
            events.append(_Event(p.number, ln.idx, n, base, basis, strength, "heading", ln.text, top=ln.idx < 5))
    return events


_OPINION = re.compile(r"(?:(?:qualified|adverse|disclaimer\s+of)\s+)?opinion")
_AUDITED = re.compile(
    r"we\s+(?:have\s+audited|were\s+engaged\s+to\s+audit)\s+(?:the\s+)?(?:accompanying\s+)?(?:ind\s*as\s+)?(standalone|consolidated)\b"
)


def _opinion_events(pages: Sequence[_Page], events: Iterable[_Event]) -> list[_Event]:
    """Auditor's reports whose title is missing in the text: "Opinion" + "we have audited the ... statements".

    Used only for a basis that has no auditor heading at all."""
    have = {e.basis for e in events if e.base == SectionType.AUDITOR_REPORT}
    out: list[_Event] = []
    for p in pages:
        m = _AUDITED.search(p.low)
        if not m or m.group(1) in have:
            continue
        for ln in p.lines:
            if _OPINION.fullmatch(ln.norm):
                have.add(m.group(1))
                out.append(_Event(p.number, ln.idx, len(p.lines), SectionType.AUDITOR_REPORT, m.group(1), 2.0,
                                  "heading", ln.text, top=ln.idx < 12))
                break
    return out


def _running_events(pages: Sequence[_Page], heading_events: Iterable[_Event]) -> list[_Event]:
    """Heading texts that repeat on 3+ pages are running headers/footers."""
    by_text: dict[str, list[_Event]] = defaultdict(list)
    for ev in heading_events:
        if ev.kind == "heading":
            by_text[hnorm(ev.text)].append(ev)
    out = []
    for evs in by_text.values():
        # a running label sits in the header/footer zone (or is marked "contd.")
        zone = [
            e for e in evs
            if e.line < 5 or e.line >= e.n_lines - 4 or _is_contd(e.text) or abs(e.line - e.n_lines / 2) <= 3
        ]
        if len({e.page for e in zone}) >= 3:
            for e in zone:
                e.kind = "running"
                e.strength = 3.0
                out.append(e)
    return out


def _drop_navigation_tabs(events: list[_Event], n_pages: int) -> list[_Event]:
    """Remove labels of a navigation bar ("Board's Report | Corporate Governance | Notice" on every page).

    A real running header stays inside its section; a tab is on many pages from the start to the end.
    Notes and statements are not checked: their running headers can cover half of a report.
    """
    pages_of: dict[str, set[int]] = defaultdict(set)
    for e in events:
        if e.kind == "running" and e.base not in (SectionType.NOTES, *STATEMENTS):
            pages_of[hnorm(e.text)].add(e.page)
    tabs = {
        t for t, pp in pages_of.items()
        if len(pp) >= 10 and len(pp) > 0.25 * n_pages and max(pp) - min(pp) > 0.6 * n_pages
    }
    return [e for e in events if not (e.kind == "running" and hnorm(e.text) in tabs)]


def _contradicted(ev: _Event, current: _Event | None, events: Sequence[_Event]) -> bool:
    """The current section's running header continues right after this heading -> sub-heading."""
    if current is None:
        return False
    cur_key = (current.base, current.basis)
    for other in events:
        if other.pos <= ev.pos:
            continue
        if other.page > ev.page + 2:
            break
        if (other.base, other.basis) == cur_key and other.kind in ("running", "annexure"):
            return True
        if (other.base, other.basis) == (ev.base, ev.basis) and other.kind == "running":
            return False
    return False


@dataclass
class _Ctx:
    pages: list[_Page]
    toc_pages: dict[tuple[str, str | None], list[int]] = field(default_factory=dict)

    def page(self, n: int) -> _Page | None:
        return self.pages[n - 1] if 1 <= n <= len(self.pages) else None

    def toc_near(self, base: str, basis: str | None, page: int, tol: int = 2) -> bool:
        for (b, bs), pls in self.toc_pages.items():
            if b == base and (basis is None or bs is None or bs == basis):
                if any(abs(p - page) <= tol for p in pls):
                    return True
        return False


def _accept_starts(events: list[_Event], ctx: _Ctx) -> list[_Event]:
    events.sort(key=lambda e: e.pos)
    starts: list[_Event] = []
    current: _Event | None = None
    basis_ctx: str | None = None
    notes_started: set[str] = set()
    for ev in events:
        if ev.base == "fs_block":
            basis_ctx = ev.basis or basis_ctx
            continue
        if ev.base not in LEVEL1:
            continue
        if ev.base in BASIS_TYPES and ev.basis is None:
            if current is not None and current.base == ev.base and ev.kind in ("running", "annexure"):
                continue  # running header without a basis continues the current section
            ev.basis = basis_ctx or STANDALONE
        key = (ev.base, ev.basis)
        if current is not None and key == (current.base, current.basis):
            continue  # continuation of the current section
        page = ctx.page(ev.page)
        assert page is not None
        toc_ok = ctx.toc_near(ev.base, ev.basis, ev.page)
        ev.confirmed = toc_ok
        if ev.kind == "annexure":
            # "Annexure X to the Board's Report" continues the directors' report only if it was seen before
            if not any(s.base == SectionType.DIRECTORS_REPORT for s in starts):
                continue
        elif ev.kind == "heading":
            if ev.strength < 2 and not toc_ok and not (ev.top and ev.base == SectionType.AGM_NOTICE):
                continue
            if not ev.top and not toc_ok and _refers_elsewhere(page, ev.line):
                continue
            explicit_audit = ev.base == SectionType.AUDITOR_REPORT and (
                _basis_in(hnorm(ev.text)) is not None or bool(_OPINION.fullmatch(hnorm(ev.text)))
            )
            if not explicit_audit and _contradicted(ev, current, events):
                continue
        if ev.base == SectionType.AGM_NOTICE and ev.strength < 2:
            if not any(c in page.low for c in ("hereby given", "annual general meeting", "e-voting")):
                continue
        if ev.base == SectionType.AUDITOR_REPORT:
            if "opinion" not in page.low and "opinion" not in (ctx.page(ev.page + 1) or page).low:
                continue
            notes_started.discard(ev.basis or STANDALONE)
        if ev.base in STATEMENTS:
            if _SENTENCE.search(hnorm(ev.text)):
                continue  # "... Balance Sheet as at March 31, 2026, the Consolidated" in the audit opinion
            if (ev.basis or STANDALONE) in notes_started:
                continue
            if ev.kind == "heading" and not ev.top and any((x.base, x.basis) == key for x in starts):
                continue  # a text line of the accounting policies that ends with "Statement of Profit and Loss"
            if not (_has_cues(page, ev.base) or _has_cues(ctx.page(ev.page + 1), ev.base)):
                continue
            ev.cue = True
        if ev.base == SectionType.NOTES:
            if current is not None and current.base == SectionType.AUDITOR_REPORT and current.page == ev.page:
                continue  # an auditor's report is never shorter than one page
            if (ev.basis or STANDALONE) in notes_started and current is not None and current.base != SectionType.NOTES:
                continue  # notes do not resume after another section (spread pages)
            notes_started.add(ev.basis or STANDALONE)
        if ev.base in BASIS_TYPES and ev.basis:
            basis_ctx = ev.basis
        starts.append(ev)
        current = ev
    return starts


def _ranges(starts: list[_Event], n_pages: int) -> list[tuple[_Event, int, int]]:
    out = []
    for i, ev in enumerate(starts):
        if i + 1 < len(starts):
            nxt = starts[i + 1]
            end = nxt.page - 1 if (nxt.top or nxt.page > ev.page and _starts_at_top(nxt)) else nxt.page
            end = max(end, ev.page)
        else:
            end = n_pages
        out.append((ev, ev.page, end))
    return out


def _starts_at_top(ev: _Event) -> bool:
    if ev.top:
        return True
    # a running footer at the very end of a page: the section covers the whole page
    return ev.kind == "running" and ev.line >= ev.n_lines - 3 and ev.first_label


def _drop_short(ranges: list[tuple[_Event, int, int]]) -> list[_Event]:
    keep: list[_Event] = []
    for ev, a, b in ranges:
        min_len = MIN_PAGES.get(SectionType(ev.base)) if ev.base in SectionType._value2member_map_ else None
        if min_len and (b - a + 1) < min_len and ev.kind != "running" and not ev.confirmed:
            continue
        keep.append(ev)
    return keep


# --------------------------------------------------------------------------- nested sections


def _kam(ctx: _Ctx, a: int, b: int, basis: str | None) -> list[SectionRecord]:
    for pno in range(a, b + 1):
        page = ctx.page(pno)
        if page is None:
            continue
        for ln in page.lines:
            if len(ln.norm) <= 90 and _KAM.fullmatch(ln.norm) and not ln.norm.startswith("key audit matters are"):
                end = None
                for q in range(pno, b + 1):
                    qp = ctx.page(q)
                    if qp is None:
                        continue
                    start_idx = ln.idx + 1 if q == pno else 0
                    if any(len(x.norm) <= 120 and _KAM_END.fullmatch(x.norm) for x in qp.lines[start_idx:]):
                        end = q
                        break
                return [
                    SectionRecord(
                        section_type=make_type(SectionType.KAM, basis),
                        title=ln.text[:200],
                        page_from=pno,
                        page_to=end if end is not None else min(b, pno + 3),
                        confidence=0.85 if end is not None else 0.6,
                    )
                ]
    return []


def _auditor_annexures(ctx: _Ctx, a: int, b: int, basis: str | None) -> list[SectionRecord]:
    found: list[tuple[int, int, str, str]] = []  # page, line, kind, title
    for pno in range(a, b + 1):
        page = ctx.page(pno)
        if page is None:
            continue
        for ln in page.lines:
            if len(ln.norm) > 200 or not _AUDITOR_ANNEXURE.match(ln.norm):
                continue
            window = " ".join(x.norm for x in page.lines[ln.idx : ln.idx + 40])
            nxt = ctx.page(pno + 1)
            window_next = window + " " + (nxt.low[:3000] if nxt else "")
            head = " ".join(x.norm for x in page.lines[ln.idx : ln.idx + 8])
            if "internal financial control" in head and "order" not in head:
                kind = SectionType.IFC_REPORT
            elif re.search(r"auditor'?s'?\s+report\)\s+order|\bcaro\b|the\s+order\b", window_next) or (
                "property, plant and equipment" in window_next and "(i)" in window_next
            ):
                kind = SectionType.CARO
            elif "internal financial control" in window:
                kind = SectionType.IFC_REPORT
            else:
                continue
            if found and found[-1][0] == pno and found[-1][2] == kind:
                continue
            if found and found[-1][2] == kind:
                continue  # continuation pages of the same annexure
            found.append((pno, ln.idx, kind, ln.text[:200]))
            break
    out = []
    for i, (pno, _idx, kind, title) in enumerate(found):
        if i + 1 < len(found):
            nxt_page, nxt_idx = found[i + 1][0], found[i + 1][1]
            end = nxt_page - 1 if nxt_idx < 5 else nxt_page
        else:
            end = b
        out.append(
            SectionRecord(
                section_type=make_type(kind, basis),
                title=title,
                page_from=pno,
                page_to=max(pno, end),
                confidence=0.85,
            )
        )
    return out


def _note_subsections(ctx: _Ctx, a: int, b: int, basis: str | None) -> list[SectionRecord]:
    out: list[SectionRecord] = []
    span = max(1, b - a + 1)
    for kind, pat in NOTE_PATTERNS.items():
        cands: list[tuple[float, int, int, str, int | None]] = []  # score, page, line, title, note no.
        for pno in range(a, b + 1):
            page = ctx.page(pno)
            if page is None:
                continue
            for ln in page.lines:
                if len(ln.norm) > 110:
                    continue
                m = _NOTE_NUM.match(ln.norm)
                number, sub, rest = (int(m.group(1)), m.group(2), m.group(3)) if m else (None, None, ln.norm)
                if not pat.fullmatch(rest.strip(" :-.")):
                    continue
                score = 1.0
                if number is not None and sub is None:
                    score += 1.5
                elif number is not None:
                    score += 0.3
                if _is_contd(ln.text):
                    score -= 0.5
                cues = NOTE_CUES[kind]
                window = page.low
                nxt = ctx.page(pno + 1)
                if any(c in window for c in cues):
                    score += 1.0
                elif nxt is not None and any(c in nxt.low for c in cues):
                    score += 0.5
                if "expense" in rest:
                    score -= 1.0
                score += 0.5 * (pno - a) / span  # accounting policies come first in the notes
                cands.append((score, pno, ln.idx, ln.text[:200], number if sub is None else None))
        if not cands:
            continue
        score, pno, idx, title, number = max(cands, key=lambda c: (c[0], -c[1]))
        if score < 1.5:
            continue
        end = pno
        for q in range(pno + 1, min(b, pno + 5) + 1):
            qp = ctx.page(q)
            if qp is None:
                break
            top_heads = [_NOTE_NUM.match(x.norm) for x in qp.lines[:6]]
            new_note = any(
                h and h.group(2) is None and number is not None and int(h.group(1)) != number and len(h.group(3)) > 3
                for h in top_heads
            )
            same = any(pat.fullmatch((_NOTE_NUM.match(x.norm) or [None, None, None, x.norm])[3].strip(" :-.")) and _is_contd(x.text) for x in qp.lines[:8])  # type: ignore[index]
            if same or (not new_note and any(c in qp.low for c in NOTE_CUES[kind])):
                end = q
                continue
            break
        out.append(
            SectionRecord(
                section_type=make_type(kind, basis),
                title=title,
                page_from=pno,
                page_to=end,
                confidence=round(min(0.9, 0.4 + 0.12 * score), 2),
            )
        )
    return out


def _profiles_in(ctx: _Ctx, a: int, b: int) -> list[SectionRecord]:
    for pno in range(a, b + 1):
        page = ctx.page(pno)
        if page is None:
            continue
        for ln in page.lines:
            if len(ln.norm) <= 220 and _PROFILE.fullmatch(ln.norm):
                return [
                    SectionRecord(
                        section_type=SectionType.DIRECTOR_PROFILES,
                        title=ln.text[:200],
                        page_from=pno,
                        page_to=min(b, pno + 7),
                        confidence=0.8,
                    )
                ]
    return []


def _board_profile_pages(ctx: _Ctx, last_page: int) -> list[SectionRecord]:
    """'Board of Directors' pages in the corporate overview (before the statutory reports)."""
    out = []
    for pno in range(1, max(1, last_page)):
        page = ctx.page(pno)
        if page is None:
            continue
        head = [ln for ln in page.lines[:8] if len(ln.norm) <= 40 and _BOARD_PROFILE.fullmatch(ln.norm)]
        if not head:
            continue
        titles = len(re.findall(r"\b(?:mr|ms|mrs|dr|shri|smt)\.?\s+[a-z]", page.low))
        roles = len(re.findall(r"director|chairman|chairperson|managing", page.low))
        if titles >= 2 and roles >= 2:
            end = pno
            nxt = ctx.page(pno + 1)
            if nxt is not None and len(re.findall(r"\b(?:mr|ms|mrs|dr)\.?\s+[a-z]", nxt.low)) >= 2 and "director" in nxt.low:
                end = pno + 1
            out.append(
                SectionRecord(
                    section_type=SectionType.DIRECTOR_PROFILES,
                    title=head[0].text[:200],
                    page_from=pno,
                    page_to=end,
                    confidence=0.6,
                )
            )
            break
    return out


# --------------------------------------------------------------------------- main entry


def split_sections(document: ParsedDocument | Sequence[str]) -> list[SectionRecord]:
    """Split an annual report into sections. Input: a ParsedDocument or page texts (index 0 = page 1)."""
    texts = [p.text for p in document.pages] if isinstance(document, ParsedDocument) else list(document)
    outline = document.meta.get("outline") if isinstance(document, ParsedDocument) else None
    pages = _make_pages(texts)
    if not pages:
        return []
    ctx = _Ctx(pages)

    # 1. table of contents (printed pages -> PDF pages) and PDF bookmarks
    pmap = PageMap(pages)
    toc = parse_toc(pages)
    for e in toc:
        if e.base:
            e.pdf_page = pmap.to_pdf(e.printed_page)
    for lvl_title_page in outline or []:
        try:
            _, title, pno = lvl_title_page[:3]
        except (TypeError, ValueError):
            continue
        base, basis = classify_title(str(title))
        if base and isinstance(pno, int) and pno > 0:
            toc.append(TocEntry(title=str(title), printed_page=pno, base=base, basis=basis, pdf_page=pno))
    for e in toc:
        if e.base and e.pdf_page:
            ctx.toc_pages.setdefault((e.base, e.basis), []).append(e.pdf_page)

    # 2. headings and running headers
    toc_page_numbers = {p.number for p in pages[:12] if len([e for e in _toc_entries(p) if e.base]) >= 3}
    events = _heading_events(pages, toc_page_numbers)
    events += _opinion_events(pages, events)
    _running_events(pages, events)
    events = _drop_navigation_tabs(events, len(pages))
    for p in pages:
        for ln in p.lines:
            m = _FS_BLOCK.fullmatch(ln.norm) if len(ln.norm) < 60 else None
            if m and ln.idx < 6:
                events.append(_Event(p.number, ln.idx, len(p.lines), "fs_block", m.group(1), 1.0, "heading", ln.text))
    # running labels of two different sections on one page (two-page spread): the later one
    # does not start at the top of the page
    by_page: dict[int, list[_Event]] = defaultdict(list)
    for ev in events:
        if ev.kind == "running":
            by_page[ev.page].append(ev)
    for evs in by_page.values():
        evs.sort(key=lambda e: e.line)
        first_key = (evs[0].base, evs[0].basis)
        for e in evs:
            e.first_label = (e.base, e.basis) == first_key

    # 3. TOC entries without a matching heading become weak starts
    for e in toc:
        if not e.base or not e.pdf_page or e.base not in LEVEL1:
            continue
        near = [ev for ev in events if ev.base == e.base and abs(ev.page - e.pdf_page) <= 3]
        if not near:
            p = ctx.page(e.pdf_page)
            if p is not None:
                events.append(
                    _Event(e.pdf_page, 0, len(p.lines), e.base, e.basis, 2.0, "toc", e.title, top=True, confirmed=True)
                )

    starts = _accept_starts(events, ctx)
    ranges = _ranges(starts, len(pages))
    for _ in range(3):  # drop too-short weak sections, then recompute the ranges
        kept = _drop_short(ranges)
        if len(kept) == len(starts):
            break
        starts = kept
        ranges = _ranges(starts, len(pages))

    # 4. missing notes: the page after the last statement of a basis
    have_notes = {ev.basis for ev in starts if ev.base == SectionType.NOTES}
    inferred = False
    for basis in {ev.basis for ev in starts if ev.base in STATEMENTS} - have_notes:
        first: dict[str, int] = {}
        for ev in starts:
            if ev.base in STATEMENTS and ev.basis == basis:
                first.setdefault(ev.base, ev.page)
        begin = max(first.values())
        stop = min((ev.page for ev in starts if ev.page > begin and not (ev.base in STATEMENTS and ev.basis == basis)),
                   default=len(pages) + 1)
        for pno in range(begin + 1, stop):
            p = ctx.page(pno)
            if p is None or not _NOTES_BEGIN.search(p.low) or _STATEMENT_FOOT.search(p.low):
                continue
            # a "statement" after the first page of the notes is a line of the accounting policies
            starts = [ev for ev in starts if not (ev.base in STATEMENTS and ev.basis == basis and ev.page >= pno)]
            starts.append(_Event(pno, 0, len(p.lines), SectionType.NOTES, basis, 1.0, "inferred", "notes", top=True))
            inferred = True
            break
    if inferred:
        starts.sort(key=lambda e: e.pos)
        ranges = _ranges(starts, len(pages))

    # 5. records (merge consecutive ranges of the same type)
    records: list[SectionRecord] = []
    merged: list[tuple[_Event, int, int]] = []
    for ev, a, b in ranges:
        if merged and (merged[-1][0].base, merged[-1][0].basis) == (ev.base, ev.basis) and a <= merged[-1][2] + 1:
            merged[-1] = (merged[-1][0], merged[-1][1], max(b, merged[-1][2]))
        else:
            merged.append((ev, a, b))
    for ev, a, b in merged:
        conf = 0.5
        if ev.kind == "running":
            conf += 0.3
        elif ev.kind == "heading" and ev.strength >= 2:
            conf += 0.25 if ev.top else 0.15
        elif ev.kind == "toc":
            conf += 0.05
        elif ev.kind == "annexure":
            conf += 0.1
        if ev.confirmed or ctx.toc_near(ev.base, ev.basis, a):
            conf += 0.15
        if ev.cue:
            conf += 0.1
        records.append(
            SectionRecord(
                section_type=make_type(ev.base, ev.basis),
                title=ev.text[:200] if ev.text else None,
                page_from=a,
                page_to=b,
                confidence=round(min(conf, 0.97), 2),
            )
        )

    # 6. nested sections
    nested: list[SectionRecord] = []
    for ev, a, b in merged:
        if ev.base == SectionType.AUDITOR_REPORT:
            nested += _kam(ctx, a, b, ev.basis)
            nested += _auditor_annexures(ctx, a, b, ev.basis)
        elif ev.base == SectionType.NOTES:
            nested += _note_subsections(ctx, a, b, ev.basis)
        elif ev.base == SectionType.AGM_NOTICE:
            nested += _profiles_in(ctx, a, b)
    first_statutory = min((a for _, a, _ in merged), default=len(pages) + 1)
    nested += _board_profile_pages(ctx, first_statutory)
    all_records = records + nested
    all_records.sort(key=lambda r: (r.page_from, -(r.page_to - r.page_from), r.section_type))
    return all_records


def sections_of(records: Iterable[SectionRecord], *bases: str) -> list[SectionRecord]:
    """Records whose base type (without the basis suffix) is one of ``bases``."""
    wanted = {str(b) for b in bases}
    return [r for r in records if section_base(r.section_type) in wanted]
