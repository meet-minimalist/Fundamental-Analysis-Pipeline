"""Director and KMP profiles from the annual report (module 6).

Sections: ``director_profiles``, ``corporate_governance`` (pages about the board) and
``agm_notice`` (details of directors seeking appointment / re-appointment).

The LLM copies the profile fields as text; code parses numbers:
``parse_age``, ``parse_years`` (experience), ``parse_date_text`` (appointment date),
``normalize_role``. Fact key: ``director_profile`` (module ``people``).

``scan_dins(pages)`` is the no-LLM fallback: names written next to a DIN
("Mr. A. B. Shah (DIN: 01234567)") give minimal profiles with the page as evidence.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from stockintel.core.contracts import Evidence, ExtractedFactRecord
from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

MODULE = "people"
SCAN_VERSION = "din-scan-v1"


class DirectorProfile(EvidenceItem):
    name: str
    din: str | None = Field(default=None, description="Director Identification Number, 8 digits, as written.")
    role: str | None = Field(default=None, description="Designation as written, e.g. 'Managing Director', 'CFO'.")
    category: str | None = Field(default=None, description="e.g. Promoter, Executive, Non-Executive Independent.")
    qualifications: str | None = None
    experience_text: str | None = Field(default=None, description="Experience as written, e.g. 'over 25 years'.")
    age_text: str | None = None
    date_of_birth_text: str | None = None
    appointment_date_text: str | None = None
    other_directorships: list[str] = Field(default_factory=list, description="Names of other companies.")
    gender_hint: str | None = Field(default=None, description="Title as written: Mr, Ms, Mrs, Smt, Dr.")


class ProfilesOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    people: list[DirectorProfile] = Field(default_factory=list)


PROFILES_PROMPT = register(
    PromptTemplate(
        name="director_profiles",
        description="Directors and KMP: DIN, role, qualifications, experience, other directorships.",
        system=(
            "You read the annual report or AGM notice of an Indian listed company: board profiles, the corporate "
            "governance report, or the details of directors seeking appointment or re-appointment.\n"
            "List each director and key managerial person (CEO, CFO, company secretary) that the text describes. "
            "Copy fields as written: name, DIN, designation (role), category (promoter / executive / non-executive / "
            "independent), qualifications, experience, age or date of birth, date of first appointment, names of "
            "other companies where the person is a director, and the title (Mr / Ms / Mrs / Dr).\n"
            "Leave a field null when the text does not give it. Do not list people who are only mentioned in "
            "passing (for example a committee table without other details is enough only for name, DIN and "
            "category).\n\n" + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\nSection: {{ section }}\n\n{{ text }}",
    )
)


@register_extractor
class DirectorProfilesExtractor(Extractor):
    module = MODULE
    doc_types = ("annual_report", "agm_notice")
    section_types = ("director_profiles", "corporate_governance", "agm_notice")
    page_filters = {
        "corporate_governance": r"\bDIN\b|director identification|directorships?|composition of (the )?board",
        "agm_notice": r"\bDIN\b|seeking (re-?)?appointment|brief (resume|profile)|expertise",
    }
    output_schema = ProfilesOutput
    prompt = PROFILES_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: ProfilesOutput = output
        drafts = []
        for p in out.people:
            if not p.name.strip():
                continue
            value = profile_value(p.model_dump(exclude={"evidence"}), inp.period_end)
            drafts.append(FactDraft("director_profile", value, p.evidence))
        return drafts


# --------------------------------------------------------------------------- parsing helpers

_DIN = re.compile(r"\b(\d{8})\b")
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def parse_din(text: str | None) -> str | None:
    mt = _DIN.search(text or "")
    return mt.group(1) if mt else None


def parse_age(text: str | None, on: date | None = None) -> int | None:
    """Age from '58 years', 'Age: 58', or a date of birth (needs ``on``)."""
    if not text:
        return None
    d = parse_date_text(text)
    if d and on and d.year > 1900:
        return on.year - d.year - ((on.month, on.day) < (d.month, d.day))
    mt = re.search(r"\b(\d{2})\b", text)
    if mt and 18 <= int(mt.group(1)) <= 100:
        return int(mt.group(1))
    return None


def parse_years(text: str | None) -> float | None:
    """Experience in years: 'over 25 years' -> 25, 'three decades' -> 30, '2 decades' -> 20."""
    if not text:
        return None
    t = text.lower()
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "a": 1}
    mt = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(years?|yrs?|decades?)", t)
    if mt:
        n = float(mt.group(1))
        return n * 10 if mt.group(2).startswith("decade") else n
    mt = re.search(r"\b(one|two|three|four|five|six|a)\s+decades?", t)
    if mt:
        return float(words[mt.group(1)] * 10)
    return None


def parse_date_text(text: str | None) -> date | None:
    """'12th August, 2019', 'August 12, 2019', '12.08.2019', '12-08-2019', '2019-08-12'."""
    if not text:
        return None
    t = text.lower().replace(",", " ")
    mt = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t)
    try:
        if mt:
            return date(int(mt.group(1)), int(mt.group(2)), int(mt.group(3)))
        mt = re.search(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b", t)
        if mt:
            return date(int(mt.group(3)), int(mt.group(2)), int(mt.group(1)))
        mt = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]{3})[a-z]*\.?\s+(\d{4})\b", t)
        if mt and mt.group(2) in _MONTHS:
            return date(int(mt.group(3)), _MONTHS[mt.group(2)], int(mt.group(1)))
        mt = re.search(r"\b([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\s+(\d{4})\b", t)
        if mt and mt.group(1) in _MONTHS:
            return date(int(mt.group(3)), _MONTHS[mt.group(1)], int(mt.group(2)))
    except ValueError:
        return None
    return None


ROLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cfo", re.compile(r"chief financial officer|\bcfo\b|finance director|director\W+finance", re.I)),
    ("cs", re.compile(r"company secretary|compliance officer|\bcs\b", re.I)),
    ("ceo", re.compile(r"chief executive|\bceo\b", re.I)),
    ("md", re.compile(r"managing director|\bm\.?d\.?\b|joint managing", re.I)),
    ("independent_director", re.compile(r"independent", re.I)),
    ("chairman", re.compile(r"chair(man|person|woman)", re.I)),
    ("director", re.compile(r"director|whole[- ]time", re.I)),
)


def normalize_role(role: str | None, category: str | None = None) -> list[str]:
    """Roles of ``contracts.CompanyRoleRecord`` from designation and category text."""
    text = f"{role or ''} {category or ''}"
    if re.search(r"non[- ]independent", text, re.I):
        text = re.sub(r"non[- ]independent", "non_indep", text, flags=re.I)
    roles = [name for name, rx in ROLE_PATTERNS if rx.search(text)]
    if "independent_director" in roles and "director" in roles:
        roles.remove("director")
    return roles or ["director"]


def gender_from_title(*texts: str | None) -> str | None:
    for t in texts:
        mt = re.match(r"\s*(mrs|ms|smt|miss|kum)\b", t or "", re.I)
        if mt:
            return "female"
        if re.match(r"\s*(mr|shri|sh)\b", t or "", re.I):
            return "male"
    return None


def profile_value(raw: dict[str, Any], on: date | None) -> dict[str, Any]:
    """LLM text fields + parsed numbers (code)."""
    v = {k: val for k, val in raw.items() if val not in (None, "", [])}
    v["din"] = parse_din(raw.get("din"))
    v["roles"] = normalize_role(raw.get("role"), raw.get("category"))
    age = parse_age(raw.get("age_text"), on) or parse_age(raw.get("date_of_birth_text"), on)
    if age:
        v["age"] = age
    yrs = parse_years(raw.get("experience_text"))
    if yrs is not None:
        v["experience_years"] = yrs
    appointed = parse_date_text(raw.get("appointment_date_text"))
    if appointed:
        v["appointment_date"] = appointed.isoformat()
    g = gender_from_title(raw.get("gender_hint"), raw.get("name"))
    if g:
        v["gender"] = g
    v["other_directorships"] = [s.strip() for s in raw.get("other_directorships") or [] if s and s.strip()]
    return {k: val for k, val in v.items() if val is not None}


# --------------------------------------------------------------------------- no-LLM fallback

_NAME_DIN = re.compile(
    r"(?P<title>\b(?:Mr|Mrs|Ms|Dr|Shri|Smt|Prof)\.?\s+)?(?P<name>[A-Z][A-Za-z.']+(?:\s+[A-Z][A-Za-z.']*){1,5}?)"
    r"\s*[,(\[]?\s*(?:\n\s*)?(?:\(?\s*)?DIN\s*(?:No\.?|Number)?\s*[:\-–]?\s*(?P<din>\d{8})",
)
_BAD_NAME = re.compile(r"\b(director|company|limited|ltd|board|meeting|notice|resolution|the|of|and|for|name)\b", re.I)


def scan_dins(pages: list[str], period_end: date | None = None) -> list[ExtractedFactRecord]:
    """Names next to a DIN, one fact per DIN (first occurrence), validated by construction."""
    seen: set[str] = set()
    out: list[ExtractedFactRecord] = []
    for pno, text in enumerate(pages, start=1):
        for mt in _NAME_DIN.finditer(text or ""):
            din, name = mt.group("din"), " ".join(mt.group("name").split())
            if din in seen or _BAD_NAME.search(name) or len(name) < 5:
                continue
            seen.add(din)
            title = (mt.group("title") or "").strip()
            if not title and any(len(tok.strip(".")) < 2 and not tok.endswith(".") for tok in name.split()):
                continue  # "Mumbai U" (address text before a number), not a name
            quote = " ".join(text[mt.start() : mt.end()].split())
            ctx = text[mt.end() : mt.end() + 160]
            value: dict[str, Any] = {"name": name, "din": din, "source": "din_scan"}
            if title:
                value["gender_hint"] = title
                g = gender_from_title(title)
                if g:
                    value["gender"] = g
            roles = normalize_role(ctx.split("\n")[0] if ctx else None)
            if roles != ["director"]:
                value["roles_hint"] = roles
            out.append(ExtractedFactRecord(
                module=MODULE, key="director_din", value=value, period_end=period_end,
                evidence=Evidence(quote=quote[:500], page=pno), confidence=0.8, validated=True,
                validation_note="regex match on the page text", model=SCAN_VERSION, prompt_version=SCAN_VERSION,
            ))
    return out
