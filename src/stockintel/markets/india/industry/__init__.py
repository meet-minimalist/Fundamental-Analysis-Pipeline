"""Industry data adapters (industry level, not company level) -> ``IndustryStatRecord``.

Each adapter has a parser (tested on saved samples in ``tests/fixtures/business/``) and a fetch
function that uses ``stockintel.core.http.HttpClient`` (polite, robots.txt obeyed, no login).

=================  =====================================================  ===============================
Adapter            Coverage                                               industry_key
=================  =====================================================  ===============================
``tradestat``      Commerce Ministry Export-Import Data Bank: India's      NSE basic industry of the HS
                   imports of an HS code by country, fiscal year, USD     table ``tradestat.INDUSTRY_HS``
                   million (or INR crore). Raw-material source countries.
``amfi_aum``       AMFI monthly report: mutual-fund industry AUM,          ``Asset Management Company``
                   average AUM, folios, net inflows by scheme group.
``ppac``           PPAC (Ministry of Petroleum): monthly domestic          ``Refineries & Marketing``
                   consumption of petroleum products ('000 tonnes).
=================  =====================================================  ===============================

Not used: SIAM statistics (subscription undertaking; no redistribution), FADA press releases
(PDF list loaded by script), Office of the Economic Adviser core-industry index (robots.txt blocks
the site for the HTTP client).

``SOURCES`` maps an adapter name to its description; ``industries_with_data()`` lists the industry
keys that an adapter can fill.
"""

from __future__ import annotations

SOURCES: dict[str, str] = {
    "tradestat": "Commerce Ministry Export-Import Data Bank - imports by HS code and country (fiscal year)",
    "amfi_aum": "AMFI monthly report - mutual-fund industry AUM, folios, flows (monthly)",
    "ppac": "PPAC - petroleum product consumption in India (monthly, '000 tonnes)",
}


def industries_with_data() -> dict[str, list[str]]:
    """industry_key -> adapters that publish data for it."""
    from stockintel.markets.india.industry import amfi_aum, ppac, tradestat

    out: dict[str, list[str]] = {k: ["tradestat"] for k in tradestat.INDUSTRY_HS}
    out.setdefault(amfi_aum.INDUSTRY_KEY, []).append("amfi_aum")
    for key in ppac.INDUSTRY_KEYS:
        out.setdefault(key, []).append("ppac")
    return out
