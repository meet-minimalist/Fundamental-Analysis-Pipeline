"""Market adapter interfaces. India now (``markets.india``); US later (``markets.us``).

Adapters only fetch and parse. They RETURN contract records (``stockintel.core.contracts``)
and never write to the database. Implementations may add more methods.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from typing import Protocol

from stockintel.core.contracts import (
    AnnouncementRecord,
    CompanyRecord,
    EventCalendarRecord,
    FilingRef,
    PriceBar,
    ShareholdingRecord,
    SurveillanceRecord,
)


class ExchangeAdapter(Protocol):
    """One stock exchange (NSE, BSE, ...)."""

    name: str

    def list_companies(self) -> Iterable[CompanyRecord]:
        """All listed equity companies with ISIN and symbol (and industry if the source has it)."""
        ...

    def daily_prices(self, trade_date: date) -> Iterable[PriceBar]:
        """End-of-day prices for all equities on one trading day (bhavcopy)."""
        ...

    def announcements(
        self, since: datetime, until: datetime | None = None, symbol: str | None = None
    ) -> Iterable[AnnouncementRecord]:
        """Corporate announcements with attachment URLs."""
        ...

    def event_calendar(self, from_date: date, to_date: date) -> Iterable[EventCalendarRecord]:
        """Board meetings and other scheduled events."""
        ...

    def financial_result_filings(self, symbol: str, from_date: date, to_date: date) -> Iterable[FilingRef]:
        """Financial-result filings (XBRL and/or PDF) of one company."""
        ...

    def annual_reports(self, symbol: str) -> Iterable[FilingRef]:
        """Annual-report PDFs of one company."""
        ...

    def shareholding(self, symbol: str, from_date: date, to_date: date) -> Iterable[ShareholdingRecord]:
        """Shareholding pattern by category per quarter."""
        ...

    def surveillance(self, as_of: date) -> Iterable[SurveillanceRecord]:
        """Stocks currently on surveillance lists."""
        ...
