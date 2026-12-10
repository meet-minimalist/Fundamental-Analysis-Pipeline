"""Common base for rating-agency adapters. Adapters return ``RatingActionRecord`` (no DB writes)."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from stockintel.core.contracts import RatingActionRecord
from stockintel.core.http import HealthHook, HttpClient
from stockintel.core.logging import get_logger
from stockintel.markets.india.cra.parse import ParsedRating, parse_rating_text

log = get_logger(__name__)


class RatingAgencyAdapter:
    """One credit-rating agency. Subclasses set ``agency``/``source`` and implement ``company_actions``."""

    agency: str = ""
    source: str = ""

    def __init__(self, http: HttpClient | None = None, *, health_hook: HealthHook | None = None):
        self._own = http is None
        self.http = http or HttpClient(self.source, health_hook=health_hook)

    def close(self) -> None:
        if self._own:
            self.http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # subclasses ------------------------------------------------------------------

    def company_actions(self, company_name: str) -> list[RatingActionRecord]:
        """Rating actions / current ratings that the agency shows for one company name.

        Records carry the agency's own company name in ``company_name``; matching to our
        company table happens in ``risk_service``.
        """
        raise NotImplementedError

    # helpers ---------------------------------------------------------------------

    def record(
        self,
        *,
        company_name: str,
        parsed: ParsedRating,
        action_date: date,
        source_ref: str,
        rationale_url: str | None = None,
        instrument: str | None = None,
        amount_cr: Decimal | None = None,
    ) -> RatingActionRecord:
        return RatingActionRecord(
            company_name=company_name.strip(),
            agency=self.agency,
            instrument=instrument,
            amount_cr=amount_cr,
            rating=parsed.rating,
            outlook=parsed.outlook,
            watch=parsed.watch,
            action=parsed.action,
            action_date=action_date,
            issuer_not_cooperating=parsed.issuer_not_cooperating,
            rationale_url=rationale_url,
            source_ref=source_ref[:200],
        )


def split_title(title: str) -> tuple[str, str]:
    """"Company Name: Ratings reaffirmed" -> ("Company Name", "Ratings reaffirmed")."""
    name, sep, rest = (title or "").partition(":")
    return (name.strip(), rest.strip()) if sep else (title.strip(), "")


def parse_date(text: str | None) -> date | None:
    if not text:
        return None
    text = text.strip().split("T")[0].strip()
    for cand in (text, text.split(" ")[0] if re.match(r"\d{2}-\w{3}-\d{4} ", text) else text):
        for fmt in ("%b %d, %Y", "%d %b %Y", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d %B %Y", "%B %d, %Y",
                    "%d/%m/%Y", "%m/%d/%Y"):
            try:
                return datetime.strptime(cand, fmt).date()
            except ValueError:
                continue
    m = re.match(r"(\d{4}-\d{2}-\d{2})", text)
    if m:
        return date.fromisoformat(m.group(1))
    return None


def to_decimal(text: object) -> Decimal | None:
    if text is None:
        return None
    s = re.sub(r"[^0-9.]", "", str(text))
    try:
        return Decimal(s) if s and s != "." else None
    except InvalidOperation:
        return None


__all__ = ["RatingAgencyAdapter", "split_title", "parse_date", "to_decimal", "parse_rating_text"]
