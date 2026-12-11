"""Supply chain (module 9): raw materials, imported share, source countries, suppliers, commodities.

Inputs: validated facts of module ``supply_chain`` and XBRL cost of materials (``FinData``); industry
import data from ``industry_stat`` (``markets/india/industry/tradestat.py``, industry level only).

``imported_raw_material_share`` (pct, FY) - first rule that applies:

1. ``consumption_split`` fact: imported / (imported + indigenous), from percentages or amounts.
2. ``imported_share`` fact: the disclosed percentage.
3. ``import_value`` fact for raw materials (CIF value) / cost of materials consumed (XBRL, same year).

The summary lists raw materials, source countries, named suppliers (or "not disclosed"), commodity
exposure, and the industry import-country mix: share of each country in India's imports of the HS codes
mapped to the company's industry (latest fiscal year).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from typing import Any

from stockintel.analytics.customers import parse_pct
from stockintel.analytics.order_book import CRORE, parse_amounts, parse_as_of
from stockintel.analytics.timeseries import FinData, metric
from stockintel.core.contracts import MetricRecord


def _g(f: Any, k: str) -> Any:
    return f.get(k) if isinstance(f, dict) else getattr(f, k, None)


def _split_share(v: dict[str, Any]) -> float | None:
    imp, ind = v.get("imported_text"), v.get("indigenous_text")
    pi, pd_ = parse_pct(imp), parse_pct(ind)
    if pi is not None and pd_ is not None and pi + pd_ > 0:
        return pi / (pi + pd_) * 100.0
    if pi is not None and pd_ is None:
        return pi
    ai, ad = parse_amounts(imp, "INR"), parse_amounts(ind, "INR")
    if ai and ad and ai[0].value_cr + ad[0].value_cr > 0:
        return ai[0].value_cr / (ai[0].value_cr + ad[0].value_cr) * 100.0
    return None


def imported_share(
    facts: Sequence[Any], fd: FinData | None, period_end: date | None
) -> tuple[float | None, dict[str, Any]]:
    for f in facts:
        if _g(f, "key") == "consumption_split":
            s = _split_share(_g(f, "value") or {})
            if s is not None:
                return s, {"method": "imported vs indigenous consumption", "page": _g(f, "page")}
    for f in facts:
        if _g(f, "key") == "imported_share":
            s = parse_pct((_g(f, "value") or {}).get("share_text"))
            if s is not None:
                return s, {"method": "disclosed share", "page": _g(f, "page")}
    if fd is not None and not fd.empty:
        for f in facts:
            v = _g(f, "value") or {}
            if _g(f, "key") != "import_value" or "raw" not in (v.get("what") or "").lower():
                continue
            amts = parse_amounts(v.get("value_text"), "INR")
            pe = parse_as_of(v.get("period_text"), period_end)
            ends = fd.fy_ends("revenue")
            fy = pe if pe in ends else (ends[-1] if ends else None)
            rm = fd.fy("cost_of_materials_consumed", fy).value if fy else None
            if amts and rm:
                return amts[0].value_cr * CRORE / rm * 100.0, {
                    "method": "CIF value of raw-material imports / cost of materials consumed (XBRL)",
                    "page": _g(f, "page"), "import_cr": round(amts[0].value_cr, 2), "fy": fy.isoformat()}
    return None, {"reason": "not disclosed"}


def industry_import_mix(stats: Sequence[Any], top: int = 8) -> dict[str, Any]:
    """Country shares of India's imports per HS code, latest fiscal year (from tradestat records)."""
    by_hs: dict[str, dict[str, Any]] = defaultdict(dict)
    for s in stats:
        meta = _g(s, "meta") or {}
        if _g(s, "source") != "tradestat" or meta.get("flow") != "import" or not meta.get("hs_code"):
            continue
        hs, pe = meta["hs_code"], _g(s, "period_end")
        cur = by_hs[hs]
        if cur and cur["period_end"] > pe:
            continue
        if not cur or cur["period_end"] < pe:
            by_hs[hs] = cur = {"period_end": pe, "countries": {}, "total": None, "unit": _g(s, "unit"),
                               "description": meta.get("description")}
        if meta.get("country") == "TOTAL":
            cur["total"] = _g(s, "value")
        elif meta.get("country") and _g(s, "value") is not None:
            cur["countries"][meta["country"]] = _g(s, "value")
    out = {}
    for hs, d in by_hs.items():
        total = d["total"] or sum(d["countries"].values())
        ranked = sorted(d["countries"].items(), key=lambda kv: -kv[1])[:top]
        out[hs] = {"fy_end": str(d["period_end"]), "unit": d["unit"], "total": total, "description": d["description"],
                   "top_countries": [{"country": c, "value": v, "share_pct": round(v / total * 100.0, 2) if total else None}
                                     for c, v in ranked]}
    return out


def compute_supply_chain(
    isin: str, facts: Sequence[Any], fd: FinData | None, industry_stats: Sequence[Any] = (),
    *, today: date | None = None,
) -> tuple[list[MetricRecord], dict[str, Any]]:
    facts = [f for f in facts if _g(f, "module") in (None, "supply_chain")]
    basis = fd.basis if fd is not None else "consolidated"
    periods = sorted({_g(f, "period_end") for f in facts if _g(f, "period_end")})
    ends = fd.fy_ends("revenue") if fd is not None and not fd.empty else []
    pe = periods[-1] if periods else (ends[-1] if ends else (today or date.today()))
    value, meta = imported_share(facts, fd, pe)
    reason = meta.pop("reason", None)
    out = [metric(isin, "imported_raw_material_share", value, pe, "FY", basis, "pct", reason, **meta)]

    def vals(key: str) -> list[dict[str, Any]]:
        return [{**(_g(f, "value") or {}), "page": _g(f, "page")} for f in facts if _g(f, "key") == key]

    suppliers = vals("supplier")
    summary = {
        "raw_materials": vals("raw_material"),
        "imported_share_pct": round(value, 2) if value is not None else None,
        "imported_share_method": meta.get("method") or reason,
        "import_values": vals("import_value"),
        "source_countries": sorted({v.get("country", "") for v in vals("source_country")} - {""}),
        "suppliers": suppliers or "not disclosed",
        "commodity_exposure": vals("commodity_exposure"),
        "industry_import_mix": industry_import_mix(industry_stats),
    }
    return out, summary
