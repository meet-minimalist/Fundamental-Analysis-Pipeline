"""Helpers for query parameters."""

from __future__ import annotations

from fastapi import HTTPException

from stockintel.api.queries import Range, parse_range


def split_values(values: list[str] | None) -> list[str]:
    """Accept repeated parameters and comma-separated values."""
    out: list[str] = []
    for v in values or []:
        out += [part.strip() for part in v.split(",") if part.strip()]
    return out


def parse_ranges(values: list[str] | None) -> list[Range]:
    """Parse ``name:min:max`` values; 422 on bad input."""
    try:
        return [parse_range(v) for v in values or [] if v.strip()]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
