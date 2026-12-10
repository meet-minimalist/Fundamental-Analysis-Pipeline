"""Small text helpers shared by modules."""

from __future__ import annotations

import re
import unicodedata

_TITLES = re.compile(r"^(mr|mrs|ms|miss|dr|shri|smt|sri|prof|ca|cs|adv)\.?\s+", re.I)


def normalize_person_name(name: str) -> str:
    """Lowercase ASCII name without titles, punctuation or extra spaces ("Mr. A. K. Shah" -> "a k shah")."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = s.strip()
    while True:
        new = _TITLES.sub("", s)
        if new == s:
            break
        s = new
    s = re.sub(r"[^a-zA-Z ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip().lower()
