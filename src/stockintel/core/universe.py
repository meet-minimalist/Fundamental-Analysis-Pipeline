"""Pilot universe: companies listed in ``config/universe.yaml``."""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core.config import load_yaml
from stockintel.core.contracts import CompanyRecord, ListingRecord
from stockintel.core.repository import save_companies


def pilot_entries() -> list[dict]:
    return list(load_yaml("universe").get("companies", []))


def watchlist_isins() -> set[str]:
    return {w["isin"] if isinstance(w, dict) else str(w) for w in load_yaml("universe").get("watchlist", [])}


def load_pilot_universe(session: Session) -> int:
    """Upsert pilot companies, mark them ``in_pilot`` and deep tier (C)."""
    records = [
        CompanyRecord(
            isin=e["isin"],
            name=e["name"],
            industry_sector=e.get("industry"),
            listings=[ListingRecord(exchange="NSE", symbol=e["symbol"], series_or_group="EQ")],
        )
        for e in pilot_entries()
    ]
    ids = save_companies(session, records)
    if ids:
        session.execute(update(m.Company).where(m.Company.id.in_(ids.values())).values(in_pilot=True, tier="C"))
    wl = watchlist_isins()
    if wl:
        session.execute(update(m.Company).where(m.Company.isin.in_(wl)).values(is_watchlist=True, tier="C"))
    return len(ids)
