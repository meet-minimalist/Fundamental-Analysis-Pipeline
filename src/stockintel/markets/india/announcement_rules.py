"""Rule-based classification of NSE / BSE corporate announcements.

``classify_announcement(rec)`` returns ``(doc_type, confidence, tags)``:

* ``doc_type`` - a ``DocType`` value (results, transcript, presentation, annual_report, ...).
* ``confidence`` - 0..1; below ~0.5 the document pipeline may ask the small LLM.
* ``tags`` - event tags for red flags and timelines, for example ``auditor_resignation``,
  ``kmp_change``, ``order_win``, ``rating``, ``acquisition``.

Rules look at the exchange category / subcategory first and the subject text second.
The first matching *type rule* (in list order) sets the doc type; every matching rule adds its tags.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from stockintel.core.contracts import DocType

D = DocType


@dataclass(frozen=True)
class Rule:
    name: str
    doc_type: DocType | None  # None = tag-only rule
    confidence: float
    tags: tuple[str, ...] = ()
    category: str | None = None  # regex on "category | subcategory"
    text: str | None = None  # regex on "subject body"
    exclude: str | None = None  # regex on all text: if it matches, the rule does not apply
    need_both: bool = False  # True: category AND text must match
    _cat: re.Pattern | None = field(default=None, compare=False, repr=False)
    _txt: re.Pattern | None = field(default=None, compare=False, repr=False)
    _exc: re.Pattern | None = field(default=None, compare=False, repr=False)

    def compiled(self) -> Rule:
        flags = re.IGNORECASE
        object.__setattr__(self, "_cat", re.compile(self.category, flags) if self.category else None)
        object.__setattr__(self, "_txt", re.compile(self.text, flags) if self.text else None)
        object.__setattr__(self, "_exc", re.compile(self.exclude, flags) if self.exclude else None)
        return self

    def match(self, cat: str, txt: str) -> tuple[bool, bool]:
        """Return (matched, matched_both)."""
        if self._exc is not None and (self._exc.search(cat) or self._exc.search(txt)):
            return False, False
        c = bool(self._cat and self._cat.search(cat))
        t = bool(self._txt and self._txt.search(txt))
        if self.need_both:
            return c and t, c and t
        return c or t, c and t


_INTIMATION = (r"(to consider|will be held|is scheduled to|prior intimation|intimation of (the )?board meeting"
               r"|board meeting intimation|notice of (the )?board meeting|board meeting (is )?to be held)")
_RESULT_WORDS = r"(financial results?|results? for the (quarter|period|half|year|nine)|un-?audited.{0,40}results?"
_RESULT_WORDS += r"|audited.{0,40}results?|integrated filing.{0,5}financ)"

RULES: tuple[Rule, ...] = tuple(
    r.compiled()
    for r in (
        # ---------------------------------------------------------------- earnings-call material
        Rule("transcript", D.TRANSCRIPT, 0.92, ("earnings_call",),
             text=r"transcript", exclude=r"intimation of (the )?schedule"),
        Rule("concall_audio", D.CONCALL_AUDIO, 0.88, ("earnings_call",),
             text=r"(audio|video)[ -]?(recording|link|file|clip)|recording of (the )?(earnings|conference|con\.?)\s*call"
                  r"|link (of|to|for) (the )?(audio|recording|webcast)|webcast",
             category=r"audio|video"),
        Rule("presentation", D.PRESENTATION, 0.9, ("investor_presentation",),
             category=r"investor presentation", text=r"investor presentation|earnings presentation"
             r"|corporate presentation|analyst presentation|results presentation"),
        # ---------------------------------------------------------------- results and board meetings
        Rule("results_clarification", D.OTHER, 0.85, ("exchange_clarification", "results_clarification"),
             category=r"clarification.{0,5}financial result|reply to clarification"),
        Rule("results_delay", D.OTHER, 0.85, ("results_delay",),
             category=r"delayed.{0,20}submission|non-submission of financial results",
             text=r"reasons? for (the )?delay(ed)? (in )?(submission|filing) of (the )?financial results"),
        Rule("results_category", D.RESULTS, 0.92, ("results",),
             category=r"^(result|financial results?|financial result updates|integrated filing.{0,3}financ)",
             exclude=_INTIMATION + r"|newspaper|press release"),
        Rule("results_outcome", D.RESULTS, 0.88, ("results", "board_outcome"),
             category=r"outcome of board meeting|board meeting", text=_RESULT_WORDS,
             need_both=True, exclude=_INTIMATION + r"|newspaper"),
        Rule("results_text", D.RESULTS, 0.8, ("results",),
             text=r"(submitted|submission of|approved|enclos\w+|attach\w+).{0,60}(un-?audited|audited)?.{0,20}"
                  r"financial results? (for|of) the (quarter|period|half|year|nine)",
             exclude=_INTIMATION + r"|newspaper|advertisement|press release|clarification"),
        Rule("board_meeting_intimation", D.BOARD_MEETING, 0.88, ("board_meeting_intimation",),
             category=r"^board meeting( intimation)?\b|prior intimation",
             text=r"(board meeting|meeting of (the )?board).{0,80}(to consider|will be held|is scheduled|to be held)"
                  r"|intimation of (the )?board meeting|board meeting intimation|prior intimation",
             exclude=r"outcome"),
        Rule("board_outcome", D.BOARD_MEETING, 0.75, ("board_outcome",),
             category=r"outcome of board meeting|outcome without intimation", text=r"outcome of (the )?board meeting"),
        # ---------------------------------------------------------------- annual report and AGM
        Rule("annual_report_category", D.ANNUAL_REPORT, 0.9, ("annual_report",),
             category=r"annual report", exclude=r"newspaper|advertisement"),
        Rule("annual_report_text", D.ANNUAL_REPORT, 0.8, ("annual_report",),
             text=r"(submission of|copy of|enclos\w+|attach\w+|submit\w*).{0,40}annual report|regulation 34\s*\(1\)",
             exclude=r"dispatch|letter to (the )?shareholder|newspaper|advertisement|intimation of (the )?web-?link"),
        Rule("brsr", D.ANNUAL_REPORT, 0.75, ("brsr",),
             text=r"business responsibility (and|&) sustainability report|\bbrsr\b",
             exclude=r"newspaper|assurance"),
        Rule("agm_notice", D.AGM_NOTICE, 0.88, ("agm",),
             text=r"notice (of|convening) (the )?(\d+\w* )?(annual general meeting|agm\b)|agm notice",
             exclude=r"newspaper|advertisement|scrutini|voting result|proceedings"),
        Rule("egm_notice", D.AGM_NOTICE, 0.75, ("egm",),
             text=r"notice (of|convening) (the )?(\d+\w* )?(extra-?ordinary general meeting|egm\b)|postal ballot notice"
                  r"|notice of postal ballot",
             exclude=r"newspaper|advertisement|scrutini|voting result|proceedings"),
        # ---------------------------------------------------------------- ratings
        Rule("credit_rating", D.RATING_RATIONALE, 0.88, ("rating",),
             category=r"credit rating",
             text=r"credit rating|rating action|\b(crisil|icra|care ratings|careedge|india ratings|acuit[eé]"
                  r"|infomerics|brickwork)\b",
             exclude=r"esg rating|monitoring agency"),
        # ---------------------------------------------------------------- people and auditors
        Rule("auditor_resignation", D.REG30_EVENT, 0.92, ("auditor_resignation", "auditor_change"),
             text=r"resignation of (the )?(m/s\.? )?.{0,60}(statutory|secretarial|internal|cost|joint)? ?auditors?\b"
                  r"|(statutory|secretarial|internal|joint) auditors?.{0,80}resign|auditors?.{0,30}(has|have) resigned"),
        Rule("auditor_appointment", D.REG30_EVENT, 0.8, ("auditor_appointment", "auditor_change"),
             text=r"(appointment|re-?appointment|change) of (the )?(m/s\.? )?.{0,40}(statutory|secretarial|internal|cost)"
                  r" auditors?",
             exclude=r"resign"),
        Rule("kmp_change", D.REG30_EVENT, 0.85, ("kmp_change",),
             category=r"change in (directorate|director|management|key managerial)|resignation of (director|company "
                      r"secretary|cfo|chief|kmp|ceo)|^resignation|^appointment|cessation|retirement|demise"
                      r"|re-?designation",
             text=r"((appoint\w*|re-?appoint\w*|resign\w*|cessation|retire\w*|demise|re-?designat\w*|vacat\w+)"
                  r"\W+(of|as|from|by)?.{0,60}(director|chief executive|chief financial|\bcfo\b|\bceo\b|\bcoo\b"
                  r"|company secretary|compliance officer|key managerial|\bkmp\b|\bsmp\b|senior management|managing"
                  r" director|whole[- ]time director|chairman|chairperson))"
                  r"|change in (the )?(directorate|management|key managerial|board of directors)",
             exclude=r"auditor|trading window|record date"),
        # ---------------------------------------------------------------- business events
        Rule("order_win", D.REG30_EVENT, 0.88, ("order_win",),
             category=r"bagging|receiving of orders|award of (order|contract)|orders?/contracts?",
             text=r"(bag\w*|receiv\w*|secur\w*|won|win\w*|award\w*|bagged|grant\w*) .{0,60}(orders?|contracts?|"
                  r"letter of (award|intent)|\bloa\b|\bloi\b|work order|purchase order)",
             exclude=r"court order|tribunal|penalty|sebi order|order passed|orders passed|tax|show cause"),
        Rule("acquisition", D.REG30_EVENT, 0.85, ("acquisition",),
             category=r"acquisition", text=r"\bacqui(re|red|ring|sition)\b.{0,80}(shares|stake|equity|company|business"
             r"|subsidiary|undertaking|entity|interest)", exclude=r"insider|regulation 7|sast|substantial acquisition|"
             r"takeover regulations|regulation 29|regulation 31|esop|buy-?back"),
        Rule("merger", D.REG30_EVENT, 0.85, ("merger",),
             category=r"amalgamation|merger|scheme of arrangement|demerger|restructuring",
             text=r"amalgamation|\bmerger\b|demerger|scheme of (arrangement|amalgamation)|slump sale"),
        Rule("divestment", D.REG30_EVENT, 0.8, ("divestment",),
             category=r"sale or disposal|divest", text=r"divest\w*|sale of (stake|shares|business|undertaking|unit)"
             r"|disposal of"),
        Rule("open_offer", D.REG30_EVENT, 0.8, ("open_offer",), text=r"open offer|public announcement.{0,40}takeover"),
        Rule("capacity", D.REG30_EVENT, 0.75, ("capacity_expansion",),
             category=r"commencement of commercial production|capacity addition",
             text=r"commencement of (commercial )?(production|operations)|capacity (expansion|addition)"
                  r"|commission\w* of (the |a |new )?(plant|unit|facility|line)"),
        Rule("insolvency", D.REG30_EVENT, 0.9, ("insolvency",),
             category=r"insolvency|cirp|liquidation",
             text=r"corporate insolvency resolution process|\bcirp\b|insolvency and bankruptcy code|\bnclt\b.{0,40}"
                  r"(admit|insolvency)|liquidation order"),
        Rule("default", D.REG30_EVENT, 0.88, ("default",),
             category=r"default", text=r"default in (re)?payment|delay in (re)?payment of (interest|principal)"
             r"|non-payment of (interest|principal)"),
        Rule("fraud", D.REG30_EVENT, 0.88, ("fraud",), text=r"\bfraud\b|forensic audit|defalcation"),
        Rule("regulatory_order", D.REGULATORY_ORDER, 0.8, ("regulatory_action",),
             category=r"action\(?s?\)? (taken|initiated) or orders? passed|penalt",
             text=r"(penalty|\bfine\b|show cause notice|demand (notice|order)|orders? passed|adjudication order"
                  r"|assessment order|search (and|&) seizure|inspection).{0,80}(sebi|gst|income[- ]tax|customs"
                  r"|enforcement directorate|court|tribunal|nclt|nclat|authority|commissioner|regulator|ministry|\brbi\b"
                  r"|\bcbi\b|tax)"),
        Rule("litigation", D.REG30_EVENT, 0.75, ("litigation",),
             category=r"litigation|dispute", text=r"pendency of litigation|litigation|arbitra\w+ award"),
        Rule("related_party", D.RPT_DISCLOSURE, 0.85, ("related_party",),
             category=r"related party", text=r"related party transactions?",
             exclude=r"board meeting intimation|to consider"),
        Rule("offer_document", D.OFFER_DOCUMENT, 0.75, ("fund_raising",),
             text=r"draft red herring|red herring prospectus|\bdrhp\b|letter of offer|placement document"
                  r"|preliminary placement|information memorandum",
             exclude=r"newspaper"),
        # ---------------------------------------------------------------- capital and ownership (tags; low value docs)
        Rule("fund_raising", D.REG30_EVENT, 0.65, ("fund_raising",),
             category=r"qualified institutional placement|fund raising|issue of securities|preferential|rights issue"
                      r"|further issue|allotment of securities|warrant",
             text=r"preferential (issue|allotment)|qualified institutions? placement|\bqip\b|rights issue|warrants"
                  r"|fund raising",
             exclude=r"esop|esos|esps|employee stock"),
        Rule("esop", D.OTHER, 0.85, ("esop",), category=r"esop|esos|esps",
             text=r"\besop\b|\besos\b|\besps\b|employee stock option"),
        Rule("buyback", D.REG30_EVENT, 0.7, ("buyback",), category=r"buy ?back", text=r"buy-?back"),
        Rule("bonus_split", D.REG30_EVENT, 0.7, ("corporate_action",), category=r"^bonus|stock split|sub-division",
             text=r"bonus (issue|shares)|stock split|sub-?division of (equity )?shares"),
        Rule("dividend", None, 0.6, ("dividend",), text=r"\bdividend\b", exclude=r"unclaimed|iepf"),
        Rule("pledge", None, 0.8, ("pledge",), category=r"encumbrance|pledge",
             text=r"encumbrance|pledg\w+|regulation 31\s*\(1\)|regulation 31\s*\(2\)"),
        Rule("sast", D.OTHER, 0.8, ("sast_disclosure",),
             category=r"takeover regulations|substantial acquisition|sast",
             text=r"regulation 29\s*\(\d\)|regulation 31\s*\(\d\)|substantial acquisition of shares and takeovers"),
        Rule("insider", D.OTHER, 0.85, ("insider_trading",), category=r"insider trading|\bpit\b",
             text=r"regulation 7\s*\(\d\).{0,80}(insider|pit)|prohibition of insider trading.{0,40}regulation 7"
                  r"|disclosures? under regulation 7"),
        Rule("promoter_reclass", D.REG30_EVENT, 0.75, ("promoter_reclassification",),
             text=r"reclassification.{0,60}promoter"),
        # ---------------------------------------------------------------- routine filings (low value)
        Rule("analyst_meet", D.OTHER, 0.8, ("analyst_meet",),
             category=r"analyst|institutional investor meet|con\.? call|investor meet",
             text=r"(schedule|intimation|outcome) of (the )?(analyst|investor|institutional)"
                  r"|analysts?/institutional investors? meet|earnings (conference )?call (is )?scheduled"),
        Rule("trading_window", D.OTHER, 0.95, ("trading_window",), category=r"trading window",
             text=r"trading window"),
        Rule("newspaper", D.OTHER, 0.9, ("newspaper_publication",), category=r"newspaper",
             text=r"newspaper (publication|advertisement)|copy of (the )?(newspaper|advertisement)"),
        Rule("exchange_query", D.OTHER, 0.9, ("exchange_clarification",),
             category=r"spurt in volume|price movement|news verification|clarification sought|clarification",
             text=r"(clarification|reply) (on|to|regarding).{0,40}(price movement|spurt|volume|news item|exchange)"),
        Rule("compliance_certificate", D.OTHER, 0.85, ("compliance_filing",),
             category=r"certificate under sebi|regulation 74|compliance certificate|registrar",
             text=r"regulation 74\s*\(5\)|regulation 40\s*\(9\)|regulation 7\s*\(3\)|compliance certificate"),
        Rule("shareholding", D.OTHER, 0.8, ("shareholding_pattern",), text=r"shareholding pattern"),
        Rule("governance_report", D.OTHER, 0.75, ("governance_report",),
             text=r"corporate governance report|regulation 27\s*\(2\)"),
        Rule("use_of_proceeds", D.OTHER, 0.8, ("use_of_proceeds",),
             category=r"monitoring agency|statement of deviation", text=r"monitoring agency report|statement of deviation"),
        Rule("voting_results", D.OTHER, 0.85, ("voting_results",),
             text=r"voting results?|s?c?rutini[sz]ers?'?s? report|proceedings of (the )?(\d+\w* )?(annual|extra)"),
        Rule("agm_misc", D.OTHER, 0.6, ("agm",), category=r"shareholders? meeting|agm|egm|postal ballot"),
        Rule("press_release", D.OTHER, 0.6, ("press_release",), category=r"press release|media release",
             text=r"press release|media release"),
        Rule("general_update", D.OTHER, 0.35, (), category=r"general updates?|updates|company update|general|others?"),
    )
)


def _get(rec: Any, key: str) -> str:
    value = rec.get(key) if isinstance(rec, Mapping) else getattr(rec, key, None)
    return str(value) if value else ""


def _norm(text: str) -> str:
    text = text.replace("’", "'").replace("–", "-").replace(" ", " ")
    return re.sub(r"\s+", " ", text).strip()


_TAG_REFINERS: tuple[tuple[str, re.Pattern], ...] = (
    ("independent_director_resignation", re.compile(r"resign\w*.{0,80}independent director|independent director.{0,80}"
                                                    r"resign", re.I)),
    ("director_resignation", re.compile(r"resign\w*.{0,80}director|director.{0,60}resign", re.I)),
    ("cfo_change", re.compile(r"chief financial officer|\bcfo\b", re.I)),
    ("ceo_change", re.compile(r"chief executive officer|\bceo\b|managing director", re.I)),
    ("cs_change", re.compile(r"company secretary|compliance officer", re.I)),
    ("kmp_resignation", re.compile(r"resign", re.I)),
)
_RATING_REFINERS: tuple[tuple[str, re.Pattern], ...] = (
    ("rating_upgrade", re.compile(r"upgrad", re.I)),
    ("rating_downgrade", re.compile(r"downgrad|rating watch with negative|negative implications", re.I)),
    ("rating_withdrawn", re.compile(r"withdraw", re.I)),
    ("issuer_not_cooperating", re.compile(r"not cooperating|non-?cooperati", re.I)),
    ("rating_default", re.compile(r"\b(d|default)\b.{0,20}rating|rating.{0,20}\bd\b", re.I)),
)


def classify_announcement(rec: Any) -> tuple[str, float, list[str]]:
    """Classify an ``AnnouncementRecord`` (or a mapping with the same keys).

    Returns ``(doc_type value, confidence 0..1, tags)``.
    """
    cat = _norm(" | ".join(t for t in (_get(rec, "category"), _get(rec, "subcategory")) if t))
    txt = _norm(" ".join(t for t in (_get(rec, "subject"), _get(rec, "body")) if t))
    doc_type: str | None = None
    confidence = 0.0
    tags: list[str] = []
    for rule in RULES:
        matched, both = rule.match(cat, txt)
        if not matched:
            continue
        for tag in rule.tags:
            if tag not in tags:
                tags.append(tag)
        if doc_type is None and rule.doc_type is not None:
            doc_type = rule.doc_type.value
            confidence = min(0.98, rule.confidence + (0.05 if both else 0.0))
    if doc_type is None:
        doc_type, confidence = D.OTHER.value, 0.3
    full = f"{cat} {txt}"
    if "kmp_change" in tags:
        for tag, pat in _TAG_REFINERS:
            if pat.search(full) and tag not in tags:
                tags.append(tag)
        if "independent_director_resignation" in tags and "director_resignation" not in tags:
            tags.append("director_resignation")
    if "rating" in tags:
        for tag, pat in _RATING_REFINERS:
            if pat.search(txt) and tag not in tags:
                tags.append(tag)
    return doc_type, round(confidence, 2), tags
