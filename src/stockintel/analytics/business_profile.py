"""Business profile (module 1): revenue mix by segment (XBRL) + products, plants, geography, model, moat (facts).

Revenue mix: XBRL segment facts (``statement = segment``, dimension = segment name) of the latest
fiscal year (else the latest half-year / 9 months / quarter). ``segment_revenue_from_operations``
(external revenue) is used when filed, else ``segment_revenue``. Segment names that differ only in
case are merged.

Metrics: ``largest_segment_share`` (pct; ``meta.segment`` = its name, ``meta.mix`` = share of every
segment, because one record per segment would collide on the metric key) and ``segment_count``.
The summary adds segment revenue in INR crore and segment growth YoY.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from stockintel.analytics.order_book import CRORE
from stockintel.analytics.timeseries import FinData, metric
from stockintel.core.contracts import MetricRecord
from stockintel.core.periods import add_months

SEGMENT_ITEMS = ("segment_revenue_from_operations", "segment_revenue")
PERIOD_PREFERENCE = ("FY", "9M", "H", "Q")


def _merge_case(dims: dict[str, float]) -> dict[str, float]:
    out: dict[str, float] = {}
    names: dict[str, str] = {}
    for k, v in dims.items():
        key = " ".join(k.lower().split())
        names.setdefault(key, k)
        out[names[key]] = v  # same segment written twice: one value (not a sum)
    return out


def segment_mix(fd: FinData | None) -> tuple[date | None, str | None, dict[str, float]]:
    """(period_end, period_type, {segment: revenue INR}) of the latest period with segment revenue."""
    if fd is None:
        return None, None, {}
    for ptype in PERIOD_PREFERENCE:
        ends = sorted({e for (item, pt, e) in fd.segments if pt == ptype and item in SEGMENT_ITEMS})
        if not ends:
            continue
        e = ends[-1]
        if ptype != "FY":
            fy = [x for (item, pt, x) in fd.segments if pt == "FY" and item in SEGMENT_ITEMS]
            if fy and max(fy) >= add_months(e, -6):
                e, ptype = max(fy), "FY"
        for item in SEGMENT_ITEMS:
            dims = fd.segments.get((item, ptype, e))
            if dims:
                dims = {k: v for k, v in _merge_case(dims).items() if v and v > 0}
                if dims:
                    return e, ptype, dims
    return None, None, {}


def segment_growth(fd: FinData, period_end: date, ptype: str) -> dict[str, float | None]:
    prev_end = add_months(period_end, -12)
    for item in SEGMENT_ITEMS:
        cur, prev = fd.segments.get((item, ptype, period_end)), fd.segments.get((item, ptype, prev_end))
        if cur and prev:
            cur, prev = _merge_case(cur), {" ".join(k.lower().split()): v for k, v in _merge_case(prev).items()}
            out = {}
            for k, v in cur.items():
                p = prev.get(" ".join(k.lower().split()))
                out[k] = round((v - p) / abs(p) * 100.0, 2) if p else None
            return out
    return {}


def _g(f: Any, k: str) -> Any:
    return f.get(k) if isinstance(f, dict) else getattr(f, k, None)


def compute_business_profile(
    isin: str, fd: FinData | None, facts: Sequence[Any] = ()
) -> tuple[list[MetricRecord], dict[str, Any]]:
    out: list[MetricRecord] = []
    pe, ptype, dims = segment_mix(fd)
    summary: dict[str, Any] = {"segments_xbrl": None}
    if dims and fd is not None:
        total = sum(dims.values())
        mix = {k: round(v / total * 100.0, 2) for k, v in sorted(dims.items(), key=lambda kv: -kv[1])}
        top = next(iter(mix))
        out.append(metric(isin, "largest_segment_share", mix[top], pe, ptype, fd.basis, "pct", segment=top, mix=mix))
        out.append(metric(isin, "segment_count", float(len(mix)), pe, ptype, fd.basis, "count"))
        summary["segments_xbrl"] = {
            "period_end": pe.isoformat(), "period_type": ptype, "mix_pct": mix,
            "revenue_cr": {k: round(v / CRORE, 2) for k, v in dims.items()},
            "growth_yoy_pct": segment_growth(fd, pe, ptype),
        }
    elif fd is not None and not fd.empty:
        summary["segments_xbrl"] = {"note": "no segment revenue in XBRL (single segment or not filed)"}

    def facts_of(key: str) -> list[dict[str, Any]]:
        return [{**(_g(f, "value") or {}), "page": _g(f, "page"), "document_id": _g(f, "document_id")}
                for f in facts if _g(f, "key") == key]

    summary.update({
        "products": facts_of("product"),
        "segments_text": facts_of("segment"),
        "plants": facts_of("plant"),
        "geography": facts_of("geography"),
        "business_model": [x.get("text") for x in facts_of("business_model")],
        "moats": facts_of("moat"),
        "market_share_claims": facts_of("market_share_claim"),
    })
    disclosed = [k for k in ("products", "plants", "geography", "business_model", "moats") if summary[k]]
    summary["not_disclosed"] = [k for k in ("products", "plants", "geography", "business_model", "moats")
                                if k not in disclosed] if facts else ["no validated business-profile facts yet"]
    return out, summary
