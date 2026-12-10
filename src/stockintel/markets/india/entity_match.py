"""Match free-text entity names (SEBI orders, IBBI lists, rating agencies, news) to listed companies.

Rule (``docs/PLAN.md``: false matches are expensive):

* name match + a second identifier (ISIN, CIN, PAN, exchange symbol) -> ``confirmed``
* name match only, with a high score                                   -> ``needs_review``
* everything else                                                       -> ``rejected``

A "name match" needs more than a fuzzy score. The distinctive words of both names must be the
same (generic words such as "India", "Industries", "Limited" do not count), and a name that says
"Private Limited" never matches a listed (public) company. So "Inalfa Gabriel Sunroof Systems Pvt.
Ltd." or "Gabriel Ventures India Private Limited" do not match "Gabriel India Ltd.".

Typical use::

    matcher = EntityMatcher.from_session(session)
    result = matcher.match_entity("Gabriel India Limited", context="... INE524A01029 ...")
    if result.status != "rejected": ...
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from stockintel.core.contracts import MatchStatus
from stockintel.core.logging import get_logger

log = get_logger(__name__)

# Score (0-100) a name must reach before it counts as a name match.
NAME_MATCH_MIN = 92.0
# A single-word company name (for example "Cupid", "RITES") is easy to confuse with other text.
# In running text it only matches when the legal suffix follows it ("Cupid Limited").
SHORT_CORE_MIN_LEN = 7

# Legal-form words. Removed from the end of a name (and "M/s" from the start).
LEGAL_SUFFIXES = {
    "limited", "ltd", "company", "co", "corporation", "corp", "inc", "incorporated", "plc", "llp",
    "private", "pvt", "pte", "pty", "public",
}
PRIVATE_MARKERS = {"private", "pvt", "pte", "pty", "llp"}
# Words that do not tell two companies apart.
GENERIC_WORDS = {
    "india", "indian", "industries", "industry", "industrial", "enterprises", "enterprise",
    "international", "global", "group", "holdings", "holding", "and", "of", "the", "for",
    "services", "service", "solutions", "technologies", "technology", "tech", "systems", "system",
    "products", "product", "infra", "infrastructure", "ventures", "venture", "trading", "traders",
    "exports", "export", "imports", "investments", "investment", "finance", "financial", "capital",
    "securities", "resources", "projects", "developers", "development", "works", "mills",
    "manufacturing", "engineering", "chemicals", "pharmaceuticals", "pharma", "foods", "power",
    "energy", "agro", "textiles", "steel", "metals", "cements", "cement", "motors", "auto",
    "limited", "ltd", "company", "co", "corporation", "corp", "private", "pvt", "new", "bharat",
    "hindustan", "national", "general", "first", "united", "royal", "super", "star", "shree", "shri",
    "sri", "om", "sai", "laxmi", "lakshmi", "ganesh", "krishna", "balaji",
}
WORD_FORMS = {"&": " and ", "+": " and "}
TITLES = {"mr", "mrs", "ms", "miss", "dr", "shri", "smt", "sh", "kum", "late", "m s", "ms."}

ISIN_RE = re.compile(r"\bIN[EF0-9][A-Z0-9]{8}[0-9]\b")
CIN_RE = re.compile(r"\b[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}\b")
PAN_RE = re.compile(r"\b[A-Z]{3}[ABCFGHLJPTK][A-Z]\d{4}[A-Z]\b")


# --------------------------------------------------------------------------- normalisation


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def _tokens(name: str) -> list[str]:
    """Lower-case word tokens. Joins initials ("E.I.D." -> "eid", "M/s" removed)."""
    text = _ascii(name or "").lower()
    text = re.sub(r"\bm\s*/\s*s\.?", " ", text)  # M/s, M/S.
    for old, new in WORD_FORMS.items():
        text = text.replace(old, new)
    text = re.sub(r"\(formerly[^)]*\)|\(earlier[^)]*\)", " ", text)
    # Join dotted initials: "e.i.d." -> "eid", "a. b. c." -> "abc"
    text = re.sub(
        r"\b(?:[a-z]\s?\.\s?){2,}", lambda m: re.sub(r"[\s.]", "", m.group(0)) + " ", text
    )
    text = re.sub(r"[^a-z0-9]+", " ", text)
    toks = text.split()
    # Join runs of single letters ("e i d parry" -> "eid parry")
    out: list[str] = []
    run: list[str] = []
    for tok in toks:
        if len(tok) == 1 and tok.isalpha():
            run.append(tok)
            continue
        if run:
            out.append("".join(run))
            run = []
        out.append(tok)
    if run:
        out.append("".join(run))
    return out


def normalize_company_name(name: str) -> str:
    """Normalised core name: lower case, no punctuation, no legal suffix, no leading "the"/"M/s".

    >>> normalize_company_name("M/s. E.I.D. Parry (India) Ltd.")
    'eid parry india'
    """
    toks = _tokens(name)
    while toks and toks[0] in {"the", "ms"}:
        toks = toks[1:]
    while toks and toks[-1] in LEGAL_SUFFIXES:
        toks = toks[:-1]
    return " ".join(toks)


def normalize_person_name(name: str) -> str:
    """Normalised person name: no titles (Mr, Ms, Dr, Shri ...), initials joined, lower case."""
    toks = [t for t in _tokens(name) if t not in TITLES]
    return " ".join(toks)


def is_private_company(name: str) -> bool:
    """True for "... Private Limited", "... Pvt. Ltd.", "... LLP" (never a listed company)."""
    return any(t in PRIVATE_MARKERS for t in _tokens(name))


def distinctive_tokens(normalized: str) -> list[str]:
    return [t for t in normalized.split() if t not in GENERIC_WORDS]


def name_score(a: str, b: str) -> float:
    """Similarity 0-100 of two normalised names (spacing differences ignored)."""
    if not a or not b:
        return 0.0
    if a == b or a.replace(" ", "") == b.replace(" ", ""):
        return 100.0
    return float(max(fuzz.token_sort_ratio(a, b), fuzz.ratio(a.replace(" ", ""), b.replace(" ", ""))))


def find_identifiers(text: str) -> dict[str, set[str]]:
    """ISINs, CINs and PANs written in a text."""
    up = (text or "").upper()
    return {
        "isin": set(ISIN_RE.findall(up)),
        "cin": set(CIN_RE.findall(up)),
        "pan": set(PAN_RE.findall(up)),
    }


# --------------------------------------------------------------------------- data


@dataclass
class CompanyRef:
    """What the matcher knows about one company."""

    company_id: int | None
    isin: str
    name: str
    symbols: set[str] = field(default_factory=set)  # NSE symbols and BSE scrip codes
    cin: str | None = None
    pan: str | None = None
    aliases: list[str] = field(default_factory=list)  # former names, short names

    def __post_init__(self) -> None:
        self.norm = normalize_company_name(self.name)
        self.alias_norms = [n for n in {normalize_company_name(a) for a in self.aliases} if n]
        self.symbols = {s.upper() for s in self.symbols if s}

    @property
    def norms(self) -> list[str]:
        return [self.norm, *[a for a in self.alias_norms if a != self.norm]]


@dataclass
class MatchResult:
    entity: str
    status: str  # MatchStatus value
    confidence: float  # 0..1
    company_id: int | None = None
    isin: str | None = None
    company_name: str | None = None
    score: float = 0.0
    identifiers: list[str] = field(default_factory=list)  # second identifiers that agreed
    reason: str = ""

    @property
    def accepted(self) -> bool:
        return self.status != MatchStatus.REJECTED


_RANK = {MatchStatus.CONFIRMED: 2, MatchStatus.NEEDS_REVIEW: 1, MatchStatus.REJECTED: 0}


def _better(a: MatchResult, b: MatchResult | None) -> bool:
    if b is None:
        return True
    return (_RANK[MatchStatus(a.status)], a.confidence) > (_RANK[MatchStatus(b.status)], b.confidence)


def _rejected(entity: str, reason: str, score: float = 0.0) -> MatchResult:
    return MatchResult(entity=entity, status=MatchStatus.REJECTED, confidence=round(score / 200, 3),
                       score=score, reason=reason)


# --------------------------------------------------------------------------- matcher


class EntityMatcher:
    """Match entity names against a list of companies (normally the ``company`` table)."""

    def __init__(self, companies: Iterable[CompanyRef], *, name_min: float = NAME_MATCH_MIN):
        self.companies = [c for c in companies if c.norm]
        self.name_min = name_min
        self._by_first: dict[str, list[CompanyRef]] = {}
        self._by_isin = {c.isin: c for c in self.companies}
        self._by_symbol: dict[str, CompanyRef] = {}
        for c in self.companies:
            for norm in c.norms:
                for tok in set(distinctive_tokens(norm) or norm.split()):
                    self._by_first.setdefault(tok, []).append(c)
            for sym in c.symbols:
                self._by_symbol.setdefault(sym, c)

    # ------------------------------------------------------------------ construction

    @classmethod
    def from_session(cls, session, *, isins: Iterable[str] | None = None) -> EntityMatcher:
        """Load companies (names, symbols, CIN, aliases from ``company.meta``) from the database."""
        from sqlalchemy import select

        from stockintel.core import models as m

        stmt = select(m.Company.id, m.Company.isin, m.Company.name, m.Company.cin, m.Company.meta)
        if isins is not None:
            stmt = stmt.where(m.Company.isin.in_(list(isins)))
        rows = session.execute(stmt).all()
        symbols: dict[int, set[str]] = {}
        for cid, sym in session.execute(select(m.Listing.company_id, m.Listing.symbol)):
            symbols.setdefault(cid, set()).add(sym)
        refs = []
        for cid, isin, name, cin, meta in rows:
            meta = meta or {}
            aliases = list(meta.get("former_names") or []) + list(meta.get("aliases") or [])
            refs.append(CompanyRef(cid, isin, name, symbols.get(cid, set()), cin, meta.get("pan"), aliases))
        return cls(refs)

    # ------------------------------------------------------------------ lookups

    def by_isin(self, isin: str) -> CompanyRef | None:
        return self._by_isin.get((isin or "").upper())

    def by_symbol(self, symbol: str) -> CompanyRef | None:
        return self._by_symbol.get((symbol or "").upper())

    def _candidates(self, norm: str) -> list[CompanyRef]:
        seen: dict[int, CompanyRef] = {}
        for tok in set(norm.split()):
            for c in self._by_first.get(tok, []):
                seen[id(c)] = c
        if not seen:  # spacing differences ("canfin" vs "can fin")
            squashed = norm.replace(" ", "")
            for c in self.companies:
                if any(n.replace(" ", "") == squashed for n in c.norms):
                    seen[id(c)] = c
        return list(seen.values())

    # ------------------------------------------------------------------ scoring

    @staticmethod
    def _second_ids(company: CompanyRef, ids: dict[str, set[str]], symbols: set[str]) -> list[str]:
        found = []
        if company.isin in ids.get("isin", set()):
            found.append("isin")
        if company.cin and company.cin.upper() in ids.get("cin", set()):
            found.append("cin")
        if company.pan and company.pan.upper() in ids.get("pan", set()):
            found.append("pan")
        if company.symbols & symbols:
            found.append("symbol")
        return found

    def _score_name(self, entity_norm: str, company: CompanyRef) -> tuple[float, str]:
        best, why = 0.0, "low name score"
        ent_dist = distinctive_tokens(entity_norm)
        for norm in company.norms:
            score = name_score(entity_norm, norm)
            comp_dist = distinctive_tokens(norm)
            if ent_dist or comp_dist:
                same = sorted(ent_dist) == sorted(comp_dist) or (
                    "".join(ent_dist) == "".join(comp_dist)
                )
                if not same:
                    score = min(score, 80.0)
                    reason = "distinctive words differ"
                else:
                    reason = "name"
            else:  # name made only of generic words ("Indian Industries")
                reason = "name" if score == 100 else "generic name"
                if score < 100:
                    score = min(score, 80.0)
            if score > best:
                best, why = score, reason
        return best, why

    # ------------------------------------------------------------------ public API

    def match_entity(
        self,
        entity: str,
        *,
        context: str = "",
        isin: str | None = None,
        symbol: str | None = None,
        cin: str | None = None,
        pan: str | None = None,
    ) -> MatchResult:
        """Best company for one entity name.

        ``context`` is extra text from the same record (title, summary); ISINs, CINs and PANs in it
        count as second identifiers. ``isin``/``symbol``/``cin``/``pan`` are identifiers that the
        source states for this entity.
        """
        ids = find_identifiers(f"{entity} {context}")
        if isin:
            ids["isin"].add(isin.upper())
        if cin:
            ids["cin"].add(cin.upper())
        if pan:
            ids["pan"].add(pan.upper())
        symbols = {symbol.upper()} if symbol else set()

        norm = normalize_company_name(entity)
        if not norm:
            return _rejected(entity, "empty name")
        if is_private_company(entity):
            return _rejected(entity, "private company (not listed)")
        best: MatchResult | None = None
        for company in self._candidates(norm):
            score, why = self._score_name(norm, company)
            second = self._second_ids(company, ids, symbols)
            if score >= self.name_min and second:
                res = MatchResult(entity, MatchStatus.CONFIRMED, round(min(1.0, 0.9 + score / 1000), 3),
                                  company.company_id, company.isin, company.name, score, second,
                                  "name + " + "+".join(second))
            elif score >= self.name_min:
                res = MatchResult(entity, MatchStatus.NEEDS_REVIEW, round(0.6 + (score - self.name_min) / 40, 3),
                                  company.company_id, company.isin, company.name, score, [], "name only")
            else:
                res = _rejected(entity, why, score)
                res.company_id, res.isin, res.company_name = None, None, company.name
            if _better(res, best):
                best = res
        return best or _rejected(entity, "no candidate")

    def match_entities(self, entities: Sequence[str], *, context: str = "") -> list[MatchResult]:
        """Best match per company over several entity names (rejected ones dropped)."""
        out: dict[str, MatchResult] = {}
        for ent in entities:
            res = self.match_entity(ent, context=context)
            if res.accepted and res.isin and _better(res, out.get(res.isin)):
                out[res.isin] = res
        return sorted(out.values(), key=lambda r: (-_RANK[MatchStatus(r.status)], -r.confidence))

    def find_in_text(self, text: str, *, require_suffix_for_short: bool = True) -> list[MatchResult]:
        """Companies whose full name appears as a phrase in running text (headlines, order titles).

        A phrase match counts as a name match (``needs_review``); an ISIN/CIN/PAN of the same
        company in the text makes it ``confirmed``. A single-word name ("Cupid", "RITES", "Nava")
        must be followed by "Limited"/"Ltd" in the text, unless it is long and unusual
        (``SHORT_CORE_MIN_LEN`` letters or more).
        """
        if not text:
            return []
        toks = _tokens(text)
        if not toks:
            return []
        joined = " " + " ".join(toks) + " "
        ids = find_identifiers(text)
        out: dict[str, MatchResult] = {}
        for company in self.companies:
            for norm in company.norms:
                phrase = f" {norm} "
                pos = joined.find(phrase)
                if pos < 0:
                    continue
                words = norm.split()
                after = joined[pos + len(phrase):].split()[:2]
                has_suffix = bool(after) and after[0] in {"limited", "ltd"}
                private = any(w in PRIVATE_MARKERS for w in after)
                if private:
                    continue
                before = joined[:pos].split()[-1:] if pos > 0 else []
                if (len(words) == 1 and require_suffix_for_short and not has_suffix
                        and (len(norm) < SHORT_CORE_MIN_LEN or norm in GENERIC_WORDS)):
                    continue
                # "... Inalfa Gabriel ..." - a one-word name inside a longer name
                if (len(words) == 1 and before and not has_suffix
                        and before[0] not in {"of", "by", "on", "in", "and", "the", "ms"}):
                    continue
                second = self._second_ids(company, ids, set())
                status = MatchStatus.CONFIRMED if second else MatchStatus.NEEDS_REVIEW
                conf = 0.95 if second else (0.75 if has_suffix or len(words) > 1 else 0.65)
                res = MatchResult(text[:200], status, conf, company.company_id, company.isin, company.name,
                                  100.0, second, "phrase" + (" + " + "+".join(second) if second else ""))
                if _better(res, out.get(company.isin)):
                    out[company.isin] = res
                break
        return sorted(out.values(), key=lambda r: (-_RANK[MatchStatus(r.status)], -r.confidence))
