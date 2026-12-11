"""Live checks of the industry adapters (run on demand: -m network)."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.network


def test_tradestat_live():
    from stockintel.markets.india.industry import tradestat

    recs = tradestat.fetch_imports("7403", 2024, industry_key="Cables - Electricals")
    assert any(r.metric == "import_hs7403_total" for r in recs)


def test_amfi_live():
    from stockintel.markets.india.industry import amfi_aum

    recs = amfi_aum.fetch_month(2026, 10)
    assert any(r.metric == "mf_aum_total" and r.value > 0 for r in recs)


def test_ppac_live():
    from stockintel.markets.india.industry import ppac

    recs = ppac.fetch_consumption("2025-2026")
    assert any(r.metric == "consumption_total" for r in recs)
