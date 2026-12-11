"""Pillar scores 0-100 from metric percentiles (``config/scoring.yaml``).

Steps (pure functions; no database here):

1. For each component metric: the latest value per company.
2. Percentile inside the peer group (``analytics.peers.peer_percentiles``: NSE basic industry, else
   industry, else sector, with ``min_peers``). When no peer group has 2 values, the whole scored
   set is used (level ``all``). The level and group size are kept in the components JSON.
3. Direction: ``higher_better`` keeps the percentile; ``lower_better`` uses ``100 - percentile``.
4. Pillar = weighted mean of the components that have a value; the weights of missing components
   are left out and the rest re-normalised. ``coverage`` = weight share that had data.
5. Total = weighted mean of the pillars that have a value (same re-normalisation).

A pillar without any component value is ``None``; a total without any pillar is ``None``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from stockintel.analytics.peers import PeerResult, peer_percentiles, percentile_of
from stockintel.core.config import load_yaml
from stockintel.core.contracts import ScoreRecord

HIGHER, LOWER = "higher_better", "lower_better"


def scoring_config() -> dict[str, Any]:
    return dict(load_yaml("scoring"))


def component_metrics(config: dict[str, Any] | None = None) -> list[str]:
    cfg = config or scoring_config()
    return sorted({c for p in (cfg.get("pillars") or {}).values() for c in (p.get("components") or {})})


def directed(percentile: float, direction: str) -> float:
    return 100.0 - percentile if direction == LOWER else percentile


@dataclass
class Component:
    name: str
    value: float | None
    percentile: float | None  # raw peer percentile (higher value -> higher percentile)
    score: float | None  # after direction
    weight: float
    direction: str
    peer_level: str | None = None
    peer_group: str | None = None
    peer_n: int = 0
    period_end: date | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "value": None if self.value is None else round(self.value, 4),
            "percentile": None if self.percentile is None else round(self.percentile, 2),
            "score": None if self.score is None else round(self.score, 2),
            "weight": self.weight,
            "direction": self.direction,
            "peer_level": self.peer_level,
            "peer_group": self.peer_group,
            "peer_n": self.peer_n,
            "period_end": self.period_end.isoformat() if self.period_end else None,
        }


def percentiles_with_fallback(
    values: dict[str, float | None], groups: dict[str, dict[str, str | None]], min_peers: int
) -> dict[str, PeerResult]:
    """Industry percentiles; companies without any usable group are ranked against all values."""
    res = peer_percentiles(values, groups, min_peers)
    present = [v for v in values.values() if v is not None]
    for isin, v in values.items():
        if v is None or res.get(isin, PeerResult(None, None, None, 0)).percentile is not None:
            continue
        if len(present) >= 2:
            res[isin] = PeerResult(percentile_of(v, present), "all", "all scored companies", len(present),
                                   len(present) < min_peers)
    return res


def weighted(parts: list[tuple[float | None, float]]) -> tuple[float | None, float]:
    """Weighted mean of the parts that have a value; returns (value, coverage 0..1)."""
    total_w = sum(w for _, w in parts)
    have = [(v, w) for v, w in parts if v is not None]
    w_have = sum(w for _, w in have)
    if not have or w_have <= 0:
        return None, 0.0
    return sum(v * w for v, w in have) / w_have, (w_have / total_w if total_w else 0.0)


def compute_scores(
    inputs: dict[str, dict[str, tuple[float | None, date | None]]],
    groups: dict[str, dict[str, str | None]],
    as_of: date,
    config: dict[str, Any] | None = None,
) -> list[ScoreRecord]:
    """``inputs``: isin -> {metric: (value, period_end)}. Returns pillar and total ScoreRecords."""
    cfg = config or scoring_config()
    min_peers = int(cfg.get("min_peers", 5))
    pillars: dict[str, Any] = cfg.get("pillars") or {}
    isins = sorted(inputs)
    pct: dict[str, dict[str, PeerResult]] = {}
    for name in component_metrics(cfg):
        vals = {i: inputs[i].get(name, (None, None))[0] for i in isins}
        pct[name] = percentiles_with_fallback(vals, groups, min_peers)

    out: list[ScoreRecord] = []
    for isin in isins:
        pillar_vals: list[tuple[float | None, float]] = []
        pillar_json: dict[str, Any] = {}
        for pname, pspec in pillars.items():
            comps: list[Component] = []
            for cname, cspec in (pspec.get("components") or {}).items():
                value, pend = inputs[isin].get(cname, (None, None))
                pr = pct[cname].get(isin) if value is not None else None
                p = pr.percentile if pr else None
                direction = cspec.get("direction", HIGHER)
                comps.append(Component(
                    cname, value, p, None if p is None else directed(p, direction), float(cspec.get("weight", 0)),
                    direction, pr.level if pr else None, pr.group if pr else None, pr.n if pr else 0, pend))
            value, cov = weighted([(c.score, c.weight) for c in comps])
            missing = [c.name for c in comps if c.score is None]
            out.append(ScoreRecord(
                isin=isin, as_of=as_of, pillar=pname, value=None if value is None else round(value, 2),
                components={
                    "components": {c.name: c.to_json() for c in comps},
                    "coverage": round(cov, 3),
                    "missing": missing,
                    "weight": float(pspec.get("weight", 0)),
                },
            ))
            pillar_vals.append((value, float(pspec.get("weight", 0))))
            pillar_json[pname] = {"value": None if value is None else round(value, 2),
                                  "weight": float(pspec.get("weight", 0)), "coverage": round(cov, 3)}
        total, tcov = weighted(pillar_vals)
        comp_cov = _component_coverage(out[-len(pillars):]) if pillars else 0.0
        out.append(ScoreRecord(
            isin=isin, as_of=as_of, pillar="total", value=None if total is None else round(total, 2),
            components={"pillars": pillar_json, "coverage": round(tcov, 3), "component_coverage": round(comp_cov, 3),
                        "method": "weighted mean of pillars with data (weights re-normalised)"},
        ))
    return out


def _component_coverage(pillar_records: list[ScoreRecord]) -> float:
    """Share of all component weight (pillar weight x component weight) that had data."""
    total = have = 0.0
    for r in pillar_records:
        pw = float(r.components.get("weight", 0))
        for c in (r.components.get("components") or {}).values():
            w = pw * float(c.get("weight") or 0)
            total += w
            if c.get("score") is not None:
                have += w
    return have / total if total else 0.0
