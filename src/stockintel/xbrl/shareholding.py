"""Shareholding-pattern XBRL (Regulation 31, quarterly) -> ShareholdingRecord + PledgeRecord.

The exchange file ("in-bse-shp" taxonomy, filed at NSE and BSE) gives, for each member of
``CategoryOfShareholdersAxis``, the number of shares, number of holders, the holding as a
fraction of total shares and the encumbered (pledged) shares.

Categories produced (``ShareholdingRecord.category``):

==================  =====================================================================
promoter            ShareholdingOfPromoterAndPromoterGroupMember
public              PublicShareholdingMember
fii                 InstitutionsForeignMember (FPIs, FDI, foreign banks ...)
dii                 InstitutionsDomesticMember (mutual funds, insurers, banks, AIFs ...)
mutual_funds        MutualFundsOrUTIMember
insurance           InsuranceCompaniesMember
government          GovernmentsMember (or the largest *Government* member)
non_institutions    NonInstitutionsMember (individuals, bodies corporate, NRIs ...)
other               NonPromoterNonPublicShareholdingMember (employee trusts, DR holders)
total               ShareholdingPatternMember (all shares; pct = 100)
==================  =====================================================================

``pct`` is in percent (29.99), converted from the fraction in the file. ``pledged_pct`` is
the share of that category's own shares that is pledged (encumbered by pledge; when the file
has no pledge-specific value, all encumbrances).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from stockintel.core.contracts import PledgeRecord, ShareholdingRecord
from stockintel.core.logging import get_logger
from stockintel.xbrl.parser import Source, XbrlInstance, XbrlParseError, _parse_date, parse_instance

log = get_logger(__name__)

CATEGORY_AXIS = "CategoryOfShareholdersAxis"

CATEGORY_MEMBERS: dict[str, tuple[str, ...]] = {
    "promoter": ("ShareholdingOfPromoterAndPromoterGroupMember",),
    "public": ("PublicShareholdingMember",),
    "fii": ("InstitutionsForeignMember", "ForeignInstitutionsMember"),
    "dii": ("InstitutionsDomesticMember", "DomesticInstitutionsMember"),
    "mutual_funds": ("MutualFundsOrUTIMember", "MutualFundsMember"),
    "insurance": ("InsuranceCompaniesMember",),
    "government": ("GovernmentsMember", "CentralGovernmentOrStateGovernmentsOrPresidentOfIndiaMember"),
    "non_institutions": ("NonInstitutionsMember",),
    "other": ("NonPromoterNonPublicShareholdingMember", "NonPromoterNonPublicMember"),
    "total": ("ShareholdingPatternMember",),
}

PCT_CONCEPT = "ShareholdingAsAPercentageOfTotalNumberOfShares"
SHARES_CONCEPT = "NumberOfShares"
HOLDERS_CONCEPT = "NumberOfShareholders"
PLEDGED_PCT = ("EncumberedShareUnderPledgedAsPercentageOfTotalNumberOfShares",
               "EncumberedSharesHeldAsPercentageOfTotalNumberOfShares")
PLEDGED_SHARES = ("NumberOfSharesEncumberedUnderPledged", "NumberOfSharesEncumbered")
PLEDGE_FLAG = "WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged"


@dataclass
class ShareholdingParse:
    isin: str
    period_end: date
    records: list[ShareholdingRecord]
    pledge: PledgeRecord | None
    meta: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def pct(self, category: str) -> float | None:
        for r in self.records:
            if r.category == category:
                return r.pct
        return None


def _category_values(inst: XbrlInstance) -> dict[str, dict[str, Decimal]]:
    """member -> {concept: value} for contexts with only the category axis."""
    out: dict[str, dict[str, Decimal]] = {}
    for f in inst.facts:
        if f.value is None:
            continue
        ctx = inst.contexts.get(f.context_id)
        if ctx is None or len(ctx.dims) != 1 or ctx.dims[0][0] != CATEGORY_AXIS:
            continue
        out.setdefault(ctx.dims[0][1], {}).setdefault(f.concept, f.value)
    return out


def _pick_member(values: dict[str, dict[str, Decimal]], category: str) -> str | None:
    for member in CATEGORY_MEMBERS[category]:
        if member in values:
            return member
    if category == "government":  # best effort: the largest member with "Government" in its name
        cands = [m for m in values if "Government" in m and "Promoter" not in m]
        if cands:
            return max(cands, key=lambda m: values[m].get(SHARES_CONCEPT, Decimal(0)))
    return None


def _first(d: dict[str, Decimal], names: tuple[str, ...]) -> Decimal | None:
    for name in names:
        if name in d:
            return d[name]
    return None


def parse_shareholding(source: Source, *, isin: str | None = None, source_url: str | None = None) -> ShareholdingParse:
    """Parse a shareholding-pattern XBRL file."""
    inst = parse_instance(source)
    warnings: list[str] = []
    file_isin = (inst.text("ISIN") or "").strip().upper() or None
    the_isin = (isin or file_isin or "").strip().upper()
    if not the_isin:
        raise XbrlParseError("No ISIN in the shareholding file; pass isin=...")
    if isin and file_isin and isin.upper() != file_isin:
        warnings.append(f"ISIN in file ({file_isin}) differs from the given ISIN ({isin}); using the given one")

    period_end = _parse_date(inst.text("DateOfReport"))
    if period_end is None:
        instants = sorted({c.end for c in inst.contexts.values() if c.instant and c.end})
        period_end = instants[-1] if instants else None
    if period_end is None:
        raise XbrlParseError("No report date in the shareholding file")

    values = _category_values(inst)
    if not values:
        raise XbrlParseError("No CategoryOfShareholdersAxis facts: not a shareholding-pattern file?")
    total_member = _pick_member(values, "total")
    total_pct = values.get(total_member or "", {}).get(PCT_CONCEPT)
    # new files: fractions (total = 1); some older files: percent (total = 100)
    if total_pct is not None:
        factor = Decimal(100) if total_pct <= Decimal("1.5") else Decimal(1)
    else:
        all_pcts = [v[PCT_CONCEPT] for v in values.values() if PCT_CONCEPT in v]
        factor = Decimal(100) if all_pcts and max(all_pcts) <= Decimal("1.0001") else Decimal(1)

    total_shares = values.get(total_member or "", {}).get(SHARES_CONCEPT)
    records: list[ShareholdingRecord] = []
    promoter_vals: dict[str, Decimal] = {}
    for category in CATEGORY_MEMBERS:
        member = _pick_member(values, category)
        if member is None:
            continue
        v = values[member]
        pct = v.get(PCT_CONCEPT)
        shares = v.get(SHARES_CONCEPT)
        holders = v.get(HOLDERS_CONCEPT)
        if pct is None and shares is not None and total_shares:
            pct_value: float | None = float(shares / total_shares * 100)
        else:
            pct_value = float(pct * factor) if pct is not None else None
        pledged = _first(v, PLEDGED_PCT)
        pledged_shares = _first(v, PLEDGED_SHARES)
        if pledged is not None:
            pledged_pct: float | None = float(pledged * factor)
        elif pledged_shares is not None and shares:
            pledged_pct = float(pledged_shares / shares * 100)
        else:
            pledged_pct = None
        if category == "promoter":
            promoter_vals = v
        records.append(
            ShareholdingRecord(
                isin=the_isin,
                period_end=period_end,
                category=category,
                pct=round(pct_value, 4) if pct_value is not None else None,
                shares=int(shares) if shares is not None else None,
                holders=int(holders) if holders is not None else None,
                pledged_pct=round(pledged_pct, 4) if pledged_pct is not None else None,
                source_url=source_url,
            )
        )
    found = {r.category for r in records}
    for needed in ("promoter", "public"):
        if needed not in found:
            warnings.append(f"Category '{needed}' not found in the file")

    pledge = _pledge(the_isin, period_end, inst, values, promoter_vals, total_member, total_shares, factor, records)
    meta = {
        "symbol": inst.text("Symbol"),
        "scrip_code": inst.text("ScripCode"),
        "company_name": inst.text("NameOfTheCompany"),
        "format_comment": inst.comment,
        "schema_ref": inst.schema_ref,
        "total_shares": int(total_shares) if total_shares is not None else None,
    }
    return ShareholdingParse(the_isin, period_end, records, pledge, meta, warnings)


def _pledge(
    isin: str,
    period_end: date,
    inst: XbrlInstance,
    values: dict[str, dict[str, Decimal]],
    promoter: dict[str, Decimal],
    total_member: str | None,
    total_shares: Decimal | None,
    factor: Decimal,
    records: list[ShareholdingRecord],
) -> PledgeRecord | None:
    promoter_rec = next((r for r in records if r.category == "promoter"), None)
    if promoter_rec is None:
        return None
    flag = (inst.text(PLEDGE_FLAG) or "").strip().lower()
    pledged_shares = _first(promoter, PLEDGED_SHARES)
    of_promoter = promoter_rec.pledged_pct
    total_vals = values.get(total_member or "", {})
    of_total_raw = _first(total_vals, PLEDGED_PCT)
    of_total: float | None = float(of_total_raw * factor) if of_total_raw is not None else None
    if of_total is None and pledged_shares is not None and total_shares:
        of_total = float(pledged_shares / total_shares * 100)
    if of_promoter is None and flag == "false":
        of_promoter, of_total = 0.0, 0.0
    return PledgeRecord(
        isin=isin,
        as_of=period_end,
        promoter_holding_pct=promoter_rec.pct,
        pledged_pct_of_promoter=round(of_promoter, 4) if of_promoter is not None else None,
        pledged_pct_of_total=round(of_total, 4) if of_total is not None else None,
        source="shp_xbrl",
    )
