"""Credit-rating agency adapters (CRISIL, ICRA, CARE, India Ratings) and the shared rating-text parser.

Acuite, Infomerics and Brickwork have no adapter yet (see ``NOT_COLLECTED``); their ratings still
arrive as exchange announcements, which ``cra.parse.parse_rating_text`` can read.
"""

from __future__ import annotations

from stockintel.markets.india.cra.base import RatingAgencyAdapter
from stockintel.markets.india.cra.care import CareAdapter
from stockintel.markets.india.cra.crisil import CrisilAdapter
from stockintel.markets.india.cra.icra import IcraAdapter
from stockintel.markets.india.cra.indiaratings import IndiaRatingsAdapter
from stockintel.markets.india.cra.parse import ParsedRating, parse_rating_actions, parse_rating_text

ADAPTERS: dict[str, type[RatingAgencyAdapter]] = {
    "crisil": CrisilAdapter,
    "icra": IcraAdapter,
    "care": CareAdapter,
    "indiaratings": IndiaRatingsAdapter,
}

NOT_COLLECTED = {
    "acuite": "No adapter yet; site search is a JavaScript app (rating list API not mapped).",
    "infomerics": "No adapter yet; Next.js site, API not mapped.",
    "brickwork": "No adapter yet; robots.txt is 404 (allowed) but rating pages are not mapped.",
}

__all__ = ["ADAPTERS", "NOT_COLLECTED", "ParsedRating", "parse_rating_text", "parse_rating_actions",
           "CrisilAdapter", "IcraAdapter", "CareAdapter", "IndiaRatingsAdapter", "RatingAgencyAdapter"]
