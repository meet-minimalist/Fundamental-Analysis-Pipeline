"""Peer percentiles inside the industry.

The peer group is the NSE basic industry. When it has fewer than ``min_peers`` companies with
a value (``config/scoring.yaml``), the industry is used, then the sector. If even the sector is
smaller, the sector is used anyway when it has at least 2 values (``meta.below_min_peers``).

Percentile = (peers below + half of the peers with an equal value, including itself) / n x 100.
Higher value -> higher percentile; the scoring engine applies the metric direction.
"""

from __future__ import annotations

from dataclasses import dataclass

from stockintel.core.config import load_yaml

LEVELS = ("industry_basic", "industry", "industry_sector")


@dataclass(frozen=True)
class PeerResult:
    percentile: float | None
    level: str | None
    group: str | None
    n: int
    below_min_peers: bool = False


def percentile_of(value: float, values: list[float]) -> float:
    below = sum(1 for v in values if v < value)
    equal = sum(1 for v in values if v == value)
    return (below + 0.5 * equal) / len(values) * 100.0


def peer_percentiles(
    values: dict[str, float | None],
    groups: dict[str, dict[str, str | None]],
    min_peers: int | None = None,
) -> dict[str, PeerResult]:
    """``values``: isin -> metric value; ``groups``: isin -> {industry_basic, industry, industry_sector}."""
    if min_peers is None:
        min_peers = int(load_yaml("scoring").get("min_peers", 5))
    members: dict[tuple[str, str], list[float]] = {}
    for isin, v in values.items():
        if v is None:
            continue
        for level in LEVELS:
            key = (groups.get(isin) or {}).get(level)
            if key:
                members.setdefault((level, key), []).append(v)
    out: dict[str, PeerResult] = {}
    for isin, v in values.items():
        if v is None:
            out[isin] = PeerResult(None, None, None, 0)
            continue
        chosen = None
        for level in LEVELS:
            key = (groups.get(isin) or {}).get(level)
            if key and len(members.get((level, key), [])) >= min_peers:
                chosen = (level, key, False)
                break
        if chosen is None:
            for level in reversed(LEVELS):
                key = (groups.get(isin) or {}).get(level)
                if key and len(members.get((level, key), [])) >= 2:
                    chosen = (level, key, True)
                    break
        if chosen is None:
            out[isin] = PeerResult(None, None, None, 1)
            continue
        vals = members[(chosen[0], chosen[1])]
        out[isin] = PeerResult(percentile_of(v, vals), chosen[0], chosen[1], len(vals), chosen[2])
    return out
