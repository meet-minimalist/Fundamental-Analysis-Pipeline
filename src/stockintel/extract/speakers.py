"""Speaker roles in earnings-call transcripts (code, no LLM).

Indian transcripts list the participants near the start::

    MANAGEMENT: MR. SRINIVAS REDDY – MANAGING DIRECTOR – MTAR TECHNOLOGIES LIMITED
                MR. GUNNESWARA RAO – CHIEF FINANCIAL OFFICER – ...
    MODERATOR:  MS. VIDHI VASA – MUFG INTIME

and every turn starts with a ``Name:`` line. ``speaker_roles`` reads the list; ``annotate`` adds the
role to each speaker line (``Srinivas Reddy [management]:``) so a small model can tell management
targets from analyst questions. Speakers not in the list (and not the moderator) are analysts.
"""

from __future__ import annotations

import re

MANAGEMENT = "management"
ANALYST = "analyst"
MODERATOR = "moderator"

_HEAD = re.compile(r"^\s*(MANAGEMENT|MODERATOR|ANALYSTS?|PARTICIPANTS?)\s*:", re.I | re.M)
_PERSON = re.compile(r"\b(?:MR|MS|MRS|DR|SHRI|SMT|CA|PROF)\.?\s+([A-Z][A-Z.\s'-]{2,60}?)\s*[–—-]", re.I)
_LIST_START = re.compile(r"\s*(?:(?:MR|MS|MRS|DR|SHRI|SMT|CA|PROF)\b\.?\s|[A-Z][A-Z.\s'-]{2,60}?\s*[–—-])")
_SPEAKER_LINE = re.compile(r"^(\s*)([A-Z][A-Za-z.'\s-]{1,60}?)\s*:\s*$", re.M)
_NOT_NAMES = {"note", "page", "source", "date", "sub", "subject", "unit", "isin", "encl", "e&oe", "to", "dear sir/ madam"}


def norm_name(name: str) -> str:
    """'B.R. PREETHAM' and 'B. R. Preetham' -> 'b r preetham'."""
    name = re.sub(r"^(mr|ms|mrs|dr|shri|smt|ca|prof)\.?\s+", "", name.strip(), flags=re.I)
    return " ".join(re.sub(r"[^a-z\s]", " ", name.lower()).split())


def speaker_roles(pages: list[str], head_pages: int = 4) -> dict[str, str]:
    """{normalized name: role} from the participant list on the first pages."""
    text = "\n".join(pages[:head_pages])
    heads = list(_HEAD.finditer(text))
    roles: dict[str, str] = {}
    for i, h in enumerate(heads):
        block = text[h.end(): heads[i + 1].start() if i + 1 < len(heads) else min(len(text), h.end() + 3000)]
        kind = h.group(1).lower()
        if not _LIST_START.match(block):  # a spoken turn ("Moderator: Ladies and gentlemen ..."), not a list
            continue
        role = MANAGEMENT if kind.startswith("management") else MODERATOR if kind.startswith("moderator") else ANALYST
        for mt in _PERSON.finditer(block):
            roles.setdefault(norm_name(mt.group(1)), role)
    roles.setdefault("moderator", MODERATOR)
    return roles


def role_of(name: str | None, roles: dict[str, str]) -> str | None:
    """Role of a speaker name. Unknown names are analysts when a management list exists."""
    if not name:
        return None
    n = norm_name(name)
    if not n or n in _NOT_NAMES:
        return None
    if n in roles:
        return roles[n]
    if n.startswith("management"):  # some transcripts print "Management:" for every answer
        return MANAGEMENT
    compact = {full.replace(" ", ""): role for full, role in roles.items()}  # 'V P Rao' vs 'V.P. Rao' / 'VP Rao'
    if n.replace(" ", "") in compact:
        return compact[n.replace(" ", "")]
    # 'Srinivas Reddy' vs 'Parvat Srinivas Reddy', 'Preetham' vs 'B R Preetham'
    for full, role in roles.items():
        a, b = set(n.split()), set(full.split())
        if a and b and (a <= b or b <= a) and len(a & b) >= 1 and (len(a & b) >= 2 or len(a) == 1 or len(b) == 1):
            return role
    return ANALYST if any(r == MANAGEMENT for r in roles.values()) else None


def annotate(pages: list[str], roles: dict[str, str]) -> list[str]:
    """Add [role] to speaker lines: 'Gunneswara Rao:' -> 'Gunneswara Rao [management]:'."""
    if not any(r == MANAGEMENT for r in roles.values()):
        return pages

    def tag(mt: re.Match[str]) -> str:
        name = mt.group(2)
        if name.isupper() and len(name.split()) == 1:  # headings such as MANAGEMENT: / MODERATOR:
            return mt.group(0)
        role = role_of(name, roles)
        return f"{mt.group(1)}{name} [{role}]:" if role else mt.group(0)

    # only "Name:" alone on its line (a speaker turn), not "Scrip Code: 543358"
    return [_SPEAKER_LINE.sub(tag, p) for p in pages]
