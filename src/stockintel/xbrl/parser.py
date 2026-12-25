"""Parse Indian exchange XBRL instance documents (NSE / BSE, SEBI "in-capmkt" taxonomy).

Two layers:

* ``parse_instance(source)`` - a small generic XBRL reader (lxml): contexts (duration /
  instant, explicit and typed dimensions), units, facts with ``decimals``. It also reads
  inline XBRL (``ix:nonFraction`` with ``scale`` / ``sign`` / ``format``).
* ``parse_results(source, isin=..., source_url=...)`` - financial results (Integrated Filing -
  Financial, or the older results XBRL) -> ``FinancialFactRecord`` list, with the template
  (corporate / nbfc / bank / insurance), the basis (standalone / consolidated), document facts
  in ``meta`` and accounting-identity warnings.

Values
------
XBRL instance values are in base units (rupees), whatever ``LevelOfRounding`` says (that
element only tells how the company rounded, for example to lakhs). Inline XBRL values are
multiplied by ``10**scale``. Per-share values get unit ``INR/share``; ratios stay fractions.

Periods
-------
Duration contexts become ``Q`` (about 3 months), ``H`` (6), ``9M`` (9) or ``FY`` (12);
instant contexts become ``I``. Statement blocks (P&L, balance sheet, cash flow) whose values
are all zero in one period are dropped: the exchange templates fill not-reported blocks with
zeros (for example the balance sheet in a Q3 filing).
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from lxml import etree

from stockintel.core.contracts import AccountingTemplate, Basis, FinancialFactRecord, PeriodType, Statement
from stockintel.core.logging import get_logger
from stockintel.xbrl import taxonomy

log = get_logger(__name__)

XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"
IX_NAMESPACES = ("http://www.xbrl.org/2013/inlineXBRL", "http://www.xbrl.org/2008/inlineXBRL")
_SKIP_NS = {XBRLI, "http://www.xbrl.org/2003/linkbase", XBRLDI}

Source = str | bytes | Path


class XbrlParseError(ValueError):
    pass


# --------------------------------------------------------------------------- generic model


@dataclass(frozen=True)
class Context:
    id: str
    start: date | None
    end: date | None  # end date, or the instant
    instant: bool
    dims: tuple[tuple[str, str], ...] = ()  # (axis local name, member local name or typed value)
    typed_axes: frozenset[str] = frozenset()

    @property
    def months(self) -> int | None:
        if self.instant or self.start is None or self.end is None:
            return None
        days = (self.end - self.start).days + 1
        return round(days / 30.44)


@dataclass
class Fact:
    concept: str  # local name
    namespace: str
    context_id: str
    unit_id: str | None
    decimals: str | None
    text: str
    value: Decimal | None = None  # numeric facts only
    is_nil: bool = False

    @property
    def is_numeric(self) -> bool:
        return self.unit_id is not None


@dataclass
class XbrlInstance:
    contexts: dict[str, Context]
    units: dict[str, str]  # unit id -> "INR" | "INR/share" | "pure" | "shares" | ...
    facts: list[Fact]
    namespaces: list[str]
    schema_ref: str | None = None
    comment: str | None = None
    inline: bool = False

    def text(self, concept: str, context_id: str | None = None) -> str | None:
        """First non-empty text value of ``concept`` (in ``context_id`` when given)."""
        for f in self.facts:
            if f.concept == concept and (context_id is None or f.context_id == context_id) and f.text:
                return f.text
        return None

    def texts_by_context(self, concept: str) -> dict[str, str]:
        return {f.context_id: f.text for f in self.facts if f.concept == concept and f.text}

    @property
    def concepts(self) -> set[str]:
        return {f.concept for f in self.facts}


def _read_bytes(source: Source) -> tuple[bytes, str | None]:
    if isinstance(source, Path):
        return source.read_bytes(), source.name
    if isinstance(source, bytes):
        return source, None
    if isinstance(source, str):
        if source.lstrip().startswith("<"):
            return source.encode("utf-8"), None
        path = Path(source)
        return path.read_bytes(), path.name
    raise TypeError(f"Unsupported source type {type(source).__name__}")


def _parse_date(text: str | None) -> date | None:
    if not text:
        return None
    text = text.strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _local(tag: str) -> tuple[str, str]:
    q = etree.QName(tag)
    return q.namespace or "", q.localname


def _measure(text: str | None) -> str:
    text = (text or "").strip()
    return text.split(":", 1)[1] if ":" in text else text


def _unit_label(unit: etree._Element) -> str:
    divide = unit.find(f"{{{XBRLI}}}divide")
    if divide is not None:
        num = [_measure(m.text) for m in divide.iter(f"{{{XBRLI}}}measure") if m.getparent().tag.endswith("unitNumerator")]
        den = [_measure(m.text) for m in divide.iter(f"{{{XBRLI}}}measure") if m.getparent().tag.endswith("unitDenominator")]
        numerator, denominator = "*".join(num), "*".join(den)
        if denominator == "shares":
            return f"{numerator}/share"
        return f"{numerator}/{denominator}"
    measures = [_measure(m.text) for m in unit.findall(f"{{{XBRLI}}}measure")]
    if len(measures) == 2 and "shares" in measures:  # some filers write INR*shares for INR/share
        other = [m for m in measures if m != "shares"][0]
        return f"{other}/share"
    return "*".join(measures) or "unknown"


def _context(el: etree._Element) -> Context:
    period = el.find(f"{{{XBRLI}}}period")
    start = end = None
    instant = False
    if period is not None:
        inst = period.findtext(f"{{{XBRLI}}}instant")
        if inst:
            end, instant = _parse_date(inst), True
        else:
            start = _parse_date(period.findtext(f"{{{XBRLI}}}startDate"))
            end = _parse_date(period.findtext(f"{{{XBRLI}}}endDate"))
    dims: list[tuple[str, str]] = []
    typed: set[str] = set()
    for member in el.iter(f"{{{XBRLDI}}}explicitMember"):
        axis = (member.get("dimension") or "").split(":")[-1]
        dims.append((axis, (member.text or "").strip().split(":")[-1]))
    for member in el.iter(f"{{{XBRLDI}}}typedMember"):
        axis = (member.get("dimension") or "").split(":")[-1]
        dims.append((axis, " ".join("".join(member.itertext()).split())))
        typed.add(axis)
    return Context(el.get("id") or "", start, end, instant, tuple(dims), frozenset(typed))


def _to_decimal(text: str) -> Decimal | None:
    cleaned = text.strip().replace(",", "")
    if cleaned in ("", "-", "--", "NA", "N.A."):
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


_IX_ZERO_FORMATS = ("zerodash", "fixed-zero", "fixedzero", "numdash")


def _ix_value(el: etree._Element) -> Decimal | None:
    text = "".join(el.itertext()).strip()
    fmt = (el.get("format") or "").split(":")[-1].lower()
    if fmt in _IX_ZERO_FORMATS or text in ("-", "–", "—"):
        value: Decimal | None = Decimal(0)
    else:
        if "commadecimal" in fmt or "numcommadecimal" in fmt:  # 1.234,56
            text = text.replace(".", "").replace(" ", "").replace(",", ".")
        text = re.sub(r"[^0-9.\-]", "", text)
        value = _to_decimal(text)
    if value is None:
        return None
    scale = el.get("scale")
    if scale:
        value = value.scaleb(int(scale))
    if el.get("sign") == "-":
        value = -value
    return value


def parse_instance(source: Source) -> XbrlInstance:
    """Read an XBRL instance (or inline XBRL) document."""
    data, _ = _read_bytes(source)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, recover=False)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as exc:
        raise XbrlParseError(f"Not well-formed XML: {exc}") from exc

    comment = None
    for node in root.itersiblings(preceding=True):
        if isinstance(node, etree._Comment):
            comment = (node.text or "").strip()
    if comment is None:
        for node in root:
            if isinstance(node, etree._Comment):
                comment = (node.text or "").strip()
                break

    contexts = {c.id: c for c in (_context(el) for el in root.iter(f"{{{XBRLI}}}context"))}
    units = {u.get("id"): _unit_label(u) for u in root.iter(f"{{{XBRLI}}}unit")}
    nsmap_values = sorted({ns for el in root.iter() if isinstance(el.tag, str) for ns in (el.nsmap or {}).values() if ns})
    schema_ref = None
    for ref in root.iter("{http://www.xbrl.org/2003/linkbase}schemaRef"):
        schema_ref = ref.get("{http://www.w3.org/1999/xlink}href")
        break

    facts: list[Fact] = []
    inline = any(el.tag.startswith(f"{{{ns}}}") for ns in IX_NAMESPACES for el in root.iter() if isinstance(el.tag, str))
    if inline:
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            ns, local = _local(el.tag)
            if ns not in IX_NAMESPACES or local not in ("nonFraction", "nonNumeric"):
                continue
            name = el.get("name") or ""
            concept = name.split(":")[-1]
            text = " ".join("".join(el.itertext()).split())
            is_nil = el.get("{http://www.w3.org/2001/XMLSchema-instance}nil") == "true"
            if local == "nonFraction":
                facts.append(Fact(concept, name.split(":")[0], el.get("contextRef") or "", el.get("unitRef"),
                                  el.get("decimals"), text, None if is_nil else _ix_value(el), is_nil))
            else:
                facts.append(Fact(concept, name.split(":")[0], el.get("contextRef") or "", None, None, text, None, is_nil))
    else:
        for el in root:
            if not isinstance(el.tag, str):
                continue
            ns, local = _local(el.tag)
            if ns in _SKIP_NS or el.get("contextRef") is None:
                continue
            text = (el.text or "").strip()
            is_nil = el.get("{http://www.w3.org/2001/XMLSchema-instance}nil") == "true"
            unit = el.get("unitRef")
            value = _to_decimal(text) if unit is not None and not is_nil else None
            if unit is None:
                text = " ".join(text.split())
            facts.append(Fact(local, ns, el.get("contextRef") or "", unit, el.get("decimals"), text, value, is_nil))
    return XbrlInstance(contexts, units, facts, nsmap_values, schema_ref, comment, inline)


# --------------------------------------------------------------------------- results


@dataclass
class ResultsParse:
    """Output of ``parse_results``."""

    isin: str | None
    symbol: str | None
    scrip_code: str | None
    company_name: str | None
    template: str
    basis: str
    facts: list[FinancialFactRecord]
    meta: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def periods(self) -> list[tuple[date, str]]:
        return sorted({(f.period_end, f.period_type) for f in self.facts})

    def value(
        self, line_item: str, period_end: date, period_type: str, dimension: str = "", statement: str | None = None
    ) -> Decimal | None:
        """Convenience lookup (tests, CLI)."""
        for f in self.facts:
            if (
                f.line_item == line_item
                and f.period_end == period_end
                and f.period_type == period_type
                and f.dimension == dimension
                and (statement is None or f.statement == statement)
            ):
                return f.value
        return None


_DOC_TEXT_KEYS = {
    "ISIN": "isin",
    "Symbol": "symbol",
    "ScripCode": "scrip_code",
    "NameOfTheCompany": "company_name",
    "TypeOfCompany": "type_of_company",
    "ClassOfSecurity": "class_of_security",
    "DateOfStartOfFinancialYear": "fy_start",
    "DateOfEndOfFinancialYear": "fy_end",
    "DateOfBoardMeetingWhenFinancialResultsWereApproved": "board_meeting_date",
    "DescriptionOfPresentationCurrency": "currency",
    "LevelOfRounding": "rounding",
    "LevelOfRoundingUsedInFinancialStatements": "rounding",
    "TypeOfReportingPeriod": "reporting_period_type",
    "ReportingQuarter": "reporting_quarter",
    "IsCompanyReportingMultisegmentOrSingleSegment": "segment_reporting",
    "DescriptionOfSingleSegment": "single_segment",
    "TypeOfCashFlowStatement": "cash_flow_type",
    "DeclarationOfUnmodifiedOpinionOrStatementOnImpactOfAuditQualification": "audit_opinion",
    "WhetherResultsAreAuditedOrUnaudited": "audited",
    "NatureOfReportStandaloneConsolidated": "nature_of_report",
    "DateOfStartOfReportingPeriod": "reporting_period_start",
    "DateOfEndOfReportingPeriod": "reporting_period_end",
}

_LABEL_CONCEPT_PRIORITY = (
    "DescriptionOfReportableSegment",
    "NameOfReportableSegment",
    "DescriptionOfOtherExpenses",
)
_LABEL_PREFIXES = ("DescriptionOf", "NameOfCounterParty", "NameOf", "TypeOf", "Particulars", "Details")
_DIMENSION_MAX = 160
# Related-party disclosure (Integrated Filing): text facts kept in the meta of each amount
_RPT_TEXT = {
    "TypeOfRelatedPartyTransaction": "rpt_type",
    "DetailsOfOtherRelatedPartyTransaction": "rpt_details",
    "RelationshipOfTheCounterpartyWithTheListedEntityOrItsSubsidiary": "rpt_relationship",
}


def _basis_from_text(text: str | None) -> str | None:
    if not text:
        return None
    low = text.lower()
    if "consolidated" in low and not low.startswith("non") and "standalone" not in low:
        return Basis.CONSOLIDATED.value
    if "standalone" in low or "non-consolidated" in low or "non consolidated" in low:
        return Basis.STANDALONE.value
    return None


def period_type_for(ctx: Context) -> str | None:
    """Q / H / 9M / FY for durations, I for instants, None for other lengths."""
    if ctx.instant:
        return PeriodType.INSTANT.value
    months = ctx.months
    return {3: PeriodType.QUARTER.value, 6: PeriodType.HALF.value, 9: PeriodType.NINE_MONTHS.value,
            12: PeriodType.YEAR.value}.get(months or -1)


def _audited(text: str | None) -> bool | None:
    if not text:
        return None
    low = text.lower()
    if low.startswith("un") or "unaudited" in low or "un-audited" in low:
        return False
    if "audited" in low:
        return True
    return None


class _Labels:
    """Human labels for dimension members (segment names, expense descriptions, ...)."""

    def __init__(self, inst: XbrlInstance):
        self.by_context: dict[str, str] = {}
        self.by_axis_member: dict[tuple[str, str], str] = {}
        self.by_member: dict[str, str] = {}
        self.rpt: dict[str, dict[str, str]] = defaultdict(dict)  # context id -> related-party details
        candidates: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for f in inst.facts:
            if f.is_numeric or not f.text:
                continue
            ctx = inst.contexts.get(f.context_id)
            if ctx is None or not ctx.dims:
                continue
            key = _RPT_TEXT.get(f.concept)
            if key:
                self.rpt[f.context_id][key] = f.text.strip()[:200]
            if f.concept in _LABEL_CONCEPT_PRIORITY:
                rank = _LABEL_CONCEPT_PRIORITY.index(f.concept)
            elif f.concept.startswith(_LABEL_PREFIXES):
                rank = 10 + next(i for i, p in enumerate(_LABEL_PREFIXES) if f.concept.startswith(p))
            else:
                continue
            if len(f.text) > 200:  # a text block, not a label
                continue
            candidates[f.context_id].append((rank, f.text))
        for ctx_id, items in candidates.items():
            label = sorted(items)[0][1]
            self.by_context[ctx_id] = label
            ctx = inst.contexts[ctx_id]
            for axis, member in ctx.dims:
                self.by_axis_member.setdefault((axis, member), label)
                if "Segment" in axis:
                    self.by_member.setdefault(member, label)

    def label(self, ctx: Context) -> str:
        parts = []
        own = self.by_context.get(ctx.id)
        for axis, member in ctx.dims:
            text = own if (own and len(ctx.dims) == 1) else None
            text = text or self.by_axis_member.get((axis, member))
            if text is None and "Segment" in axis:
                text = self.by_member.get(member)
            parts.append(text or member)
        return " | ".join(parts)[:_DIMENSION_MAX]


def parse_results(
    source: Source,
    *,
    isin: str | None = None,
    source_url: str | None = None,
    template: str | None = None,
) -> ResultsParse:
    """Parse a financial-results XBRL file into ``FinancialFactRecord`` objects.

    ``isin`` overrides the ISIN in the file. ``template`` overrides the detected template.
    """
    from stockintel.xbrl.validate import validate_facts  # local import: validate uses this module

    data, name = _read_bytes(source)
    inst = parse_instance(data)
    warnings: list[str] = []
    _add_missing_contexts(inst, warnings)
    _apply_reporting_period_overrides(inst, warnings)

    meta: dict[str, Any] = {}
    for f in inst.facts:
        key = _DOC_TEXT_KEYS.get(f.concept)
        if key and not f.is_numeric and f.text:
            ctx = inst.contexts.get(f.context_id)
            if ctx is not None and ctx.dims:
                continue
            meta.setdefault(key, f.text)
    file_isin = (meta.get("isin") or "").strip().upper() or None
    the_isin = (isin or file_isin or "").strip().upper()
    if not the_isin:
        raise XbrlParseError("No ISIN in the file; pass isin=...")
    if isin and file_isin and isin.upper() != file_isin:
        warnings.append(f"ISIN in file ({file_isin}) differs from the given ISIN ({isin}); using the given one")

    nonzero = {f.concept for f in inst.facts if f.value not in (None, Decimal(0))}
    detected = taxonomy.detect_template(
        inst.namespaces, inst.concepts, comment=inst.comment,
        source_name=(source_url or name or ""), nonzero_concepts=nonzero,
    )
    the_template = template or detected

    basis_by_ctx = {cid: _basis_from_text(t) for cid, t in inst.texts_by_context("NatureOfReportStandaloneConsolidated").items()}
    doc_basis = _basis_from_text(meta.get("nature_of_report"))
    if doc_basis is None:
        hint = (source_url or name or "").lower()
        doc_basis = Basis.CONSOLIDATED.value if "consol" in hint else None
    if doc_basis is None:
        warnings.append("Nature of report (standalone/consolidated) not found; assuming standalone")
        doc_basis = Basis.STANDALONE.value
    audited_by_ctx = {cid: _audited(t) for cid, t in inst.texts_by_context("WhetherResultsAreAuditedOrUnaudited").items()}
    doc_audited = _audited(meta.get("audited"))
    # contexts with the same period share the basis / audit status of their dimension-free context
    period_basis: dict[tuple, str] = {}
    period_audited: dict[tuple, bool | None] = {}
    for cid, ctx in inst.contexts.items():
        key = (ctx.start, ctx.end, ctx.instant)
        if basis_by_ctx.get(cid):
            period_basis.setdefault(key, basis_by_ctx[cid])  # type: ignore[arg-type]
        if cid in audited_by_ctx:
            period_audited.setdefault(key, audited_by_ctx[cid])

    labels = _Labels(inst)
    records: list[tuple[int, FinancialFactRecord]] = []
    skipped_periods: set[str] = set()
    for f in inst.facts:
        if not f.is_numeric or f.value is None:
            continue
        ctx = inst.contexts.get(f.context_id)
        if ctx is None or ctx.end is None:
            warnings.append(f"Fact {f.concept} has unknown context {f.context_id}")
            continue
        ptype = period_type_for(ctx)
        if ptype is None:
            skipped_periods.add(f"{ctx.start}..{ctx.end}")
            continue
        item = taxonomy.lookup(f.concept, the_template)
        statement, line_item = item.statement, item.line_item
        dimension = labels.label(ctx) if ctx.dims else ""
        if statement == Statement.SEGMENT.value and not ctx.dims:
            dimension = ""
        unit = inst.units.get(f.unit_id or "", f.unit_id or "")
        pkey = (ctx.start, ctx.end, ctx.instant)
        basis = period_basis.get(pkey) or doc_basis
        audited = period_audited.get(pkey, doc_audited)
        records.append(
            (
                item.priority,
                FinancialFactRecord(
                    isin=the_isin,
                    period_start=ctx.start,
                    period_end=ctx.end,
                    period_type=ptype,
                    basis=basis,
                    statement=statement,
                    line_item=line_item,
                    dimension=dimension,
                    value=f.value,
                    unit=unit[:16],
                    source_concept=f.concept[:255],
                    source_url=source_url,
                    is_audited=audited,
                    meta=dict(labels.rpt.get(ctx.id, {})) if ctx.dims else {},
                ),
            )
        )
    if skipped_periods:
        warnings.append(f"Skipped facts with unusual period lengths: {sorted(skipped_periods)}")

    facts = _drop_zero_blocks(records, warnings)
    facts = _dedupe(facts, warnings)
    for issue in validate_facts(facts, template=the_template):
        warnings.append(issue.message)

    meta.update(
        {
            "template": the_template,
            "template_detected": detected,
            "schema_ref": inst.schema_ref,
            "format_comment": inst.comment,
            "inline": inst.inline,
            "fact_count": len(inst.facts),
        }
    )
    return ResultsParse(
        isin=the_isin,
        symbol=meta.get("symbol"),
        scrip_code=meta.get("scrip_code"),
        company_name=meta.get("company_name"),
        template=the_template,
        basis=doc_basis,
        facts=facts,
        meta=meta,
        warnings=warnings,
    )


def _add_missing_contexts(inst: XbrlInstance, warnings: list[str]) -> None:
    """Old NSE files (up to about 2023) use contexts that they do not define: "OneD", "FourD", "OneI".

    The dates are in ``DateOfStart/EndOfReportingPeriod`` of the same context. An instant context ("OneI")
    has no dates: it is the period end of the duration context with the same prefix ("OneD")."""
    starts = inst.texts_by_context("DateOfStartOfReportingPeriod")
    ends = inst.texts_by_context("DateOfEndOfReportingPeriod")
    missing = {f.context_id for f in inst.facts if f.context_id not in inst.contexts}
    added = []
    for cid in sorted(missing):
        base = cid if cid in ends else re.sub(r"I$", "D", cid)
        start, end = _parse_date(starts.get(base)), _parse_date(ends.get(base))
        if start is None or end is None:
            continue
        instant = base != cid
        inst.contexts[cid] = Context(cid, None if instant else start, end, instant)
        added.append(cid)
    if added:
        warnings.append(f"Contexts not defined in the file, dates from the reporting period: {added}")


def _apply_reporting_period_overrides(inst: XbrlInstance, warnings: list[str]) -> None:
    """Fix context dates from ``DateOfStartOfReportingPeriod`` / ``DateOfEndOfReportingPeriod``.

    The older BSE results template (``in-bse-fin``) writes the same dates into every duration
    context ("OneD" = quarter, "FourD" = year to date) and gives the real period only in these
    two text facts. Dimensional contexts ("FourOperatingExpenses01D") take the dates of the
    base context with the same id prefix.
    """
    starts = inst.texts_by_context("DateOfStartOfReportingPeriod")
    ends = inst.texts_by_context("DateOfEndOfReportingPeriod")
    overrides: dict[str, tuple[date, date]] = {}
    for cid, start_text in starts.items():
        ctx = inst.contexts.get(cid)
        start, end = _parse_date(start_text), _parse_date(ends.get(cid))
        if ctx is None or ctx.instant or ctx.dims or start is None or end is None:
            continue
        if (start, end) != (ctx.start, ctx.end):
            overrides[cid] = (start, end)
    if not overrides:
        return
    prefixes = sorted(((re.sub(r"[DI]$", "", cid), cid) for cid in overrides), key=lambda kv: -len(kv[0]))
    original = dict(inst.contexts)
    for cid, ctx in original.items():
        if ctx.instant:
            continue
        new = overrides.get(cid)
        if new is None:
            for prefix, base in prefixes:
                base_ctx = original[base]
                if cid.startswith(prefix) and (ctx.start, ctx.end) == (base_ctx.start, base_ctx.end):
                    new = overrides[base]
                    break
        if new is not None:
            inst.contexts[cid] = Context(cid, new[0], new[1], False, ctx.dims, ctx.typed_axes)
    warnings.append(f"Context dates taken from DateOfStart/EndOfReportingPeriod for {sorted(overrides)}")


_BLOCK_STATEMENTS = (Statement.PL.value, Statement.BS.value, Statement.CF.value)


def _drop_zero_blocks(
    records: list[tuple[int, FinancialFactRecord]], warnings: list[str]
) -> list[tuple[int, FinancialFactRecord]]:
    """Drop statement blocks (statement x period x basis) whose values are all zero."""
    blocks: dict[tuple, list[Decimal]] = defaultdict(list)
    for _, r in records:
        if r.statement in _BLOCK_STATEMENTS and r.dimension == "":
            blocks[(r.statement, r.period_end, r.period_type, r.basis)].append(r.value or Decimal(0))
    empty = {key for key, values in blocks.items() if all(v == 0 for v in values)}
    if not empty:
        return records
    for key in sorted(empty, key=str):
        warnings.append(f"Dropped all-zero {key[0]} block for {key[2]} {key[1]} ({key[3]}): not reported")
    return [(p, r) for p, r in records if (r.statement, r.period_end, r.period_type, r.basis) not in empty]


def _dedupe(records: list[tuple[int, FinancialFactRecord]], warnings: list[str]) -> list[FinancialFactRecord]:
    """One record per unique key (the database key); lower priority number wins."""
    best: dict[tuple, tuple[int, FinancialFactRecord]] = {}
    for prio, r in records:
        key = (r.period_end, r.period_type, r.basis, r.statement, r.line_item, r.dimension)
        current = best.get(key)
        if current is None or prio < current[0]:
            best[key] = (prio, r)
        elif prio == current[0] and current[1].value != r.value:
            if r.dimension:
                # two members with the same label: keep both, make the label unique
                n = 2
                while True:
                    alt = (key[0], key[1], key[2], key[3], key[4], f"{r.dimension} #{n}"[:_DIMENSION_MAX])
                    if alt not in best:
                        best[alt] = (prio, r.model_copy(update={"dimension": alt[5]}))
                        break
                    n += 1
            else:
                warnings.append(
                    f"Two values for {r.line_item} {r.period_type} {r.period_end}: "
                    f"{current[1].value} ({current[1].source_concept}) and {r.value} ({r.source_concept}); kept the first"
                )
    return [r for _, r in best.values()]


def summarize(result: ResultsParse) -> dict[str, Any]:
    """Short summary (CLI): counts per statement and period."""
    counts: dict[str, int] = defaultdict(int)
    for f in result.facts:
        counts[f"{f.statement}:{f.period_type}:{f.period_end}"] += 1
    return {
        "isin": result.isin,
        "symbol": result.symbol,
        "template": result.template,
        "basis": result.basis,
        "facts": len(result.facts),
        "raw_facts": sum(1 for f in result.facts if f.line_item.startswith(taxonomy.RAW_PREFIX)),
        "blocks": dict(sorted(counts.items())),
        "warnings": len(result.warnings),
    }


__all__ = [
    "AccountingTemplate",
    "Context",
    "Fact",
    "ResultsParse",
    "XbrlInstance",
    "XbrlParseError",
    "parse_instance",
    "parse_results",
    "period_type_for",
    "summarize",
]
