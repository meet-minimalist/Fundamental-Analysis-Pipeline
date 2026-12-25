"""Valuation metrics (period type ``D`` = as of the price date).

* ``market_cap``        price x shares (INR)
* ``pe_ttm``            market cap / TTM profit to owners (None when profit <= 0)
* ``pb``                market cap / equity to owners
* ``ev``                market cap + total debt - cash_like (+ minority interest) (INR)
* ``ev_ebitda``         ev / TTM EBITDA (None when EBITDA <= 0); also saved as ``ev_ebitda_vs_peers``
                        (the scoring engine turns it into an industry percentile)
* ``fcf_yield``         TTM free cash flow / market cap (percent)
* ``earnings_yield``    TTM profit / market cap (percent)
* ``pe_vs_own_history`` percentile (0-100) of today's P/E within the company's own P/E history
                        (P/E at each past quarter end = close price x shares then / TTM profit then); needs 8 points
* ``implied_growth``    reverse DCF: the yearly growth of the base cash flow for 10 years that makes
                        the present value equal the market cap. Assumptions (``DCF_ASSUMPTIONS``):
                        cost of equity 12 %, terminal growth 5 %, 10 years. Base = TTM FCF, or TTM
                        profit when FCF <= 0 (meta ``base``). None when both are <= 0.
* ``implied_growth_gap`` actual growth (3Y PAT CAGR, else TTM PAT growth, else TTM revenue growth)
                        minus implied growth, in percentage points.

Shares: shareholding "total" shares when known, else paid-up capital / face value.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

from stockintel.analytics.timeseries import FinData, metric, safe_div
from stockintel.core.contracts import AccountingTemplate, MetricRecord

DCF_ASSUMPTIONS = {"discount_rate": 0.12, "terminal_growth": 0.05, "years": 10}


def dcf_value(base: float, g: float, r: float, tg: float, years: int) -> float:
    """Present value of ``base`` growing at ``g`` for ``years`` years, plus a Gordon terminal value."""
    pv, cf = 0.0, base
    for t in range(1, years + 1):
        cf *= 1 + g
        pv += cf / (1 + r) ** t
    terminal = cf * (1 + tg) / (r - tg)
    return pv + terminal / (1 + r) ** years


def reverse_dcf(market_cap: float, base: float, *, discount_rate: float = 0.12, terminal_growth: float = 0.05,
                years: int = 10) -> float | None:
    """Growth rate (fraction) implied by the market cap. None when it is outside -50 % .. +100 %."""
    if base <= 0 or market_cap <= 0:
        return None
    lo, hi = -0.5, 1.0
    f = lambda g: dcf_value(base, g, discount_rate, terminal_growth, years) - market_cap  # noqa: E731
    if f(lo) > 0 or f(hi) < 0:
        return None
    for _ in range(100):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def own_history_percentile(current: float | None, history: Sequence[float], min_points: int = 8) -> float | None:
    """Percent of past values below ``current`` (ties count half). None with fewer than ``min_points``."""
    hist = [h for h in history if h is not None]
    if current is None or len(hist) < min_points:
        return None
    below = sum(1 for h in hist if h < current)
    equal = sum(1 for h in hist if h == current)
    return (below + 0.5 * equal) / len(hist) * 100.0


def shares_from_capital(fd: FinData, end: date) -> float | None:
    for pt in ("Q", "H", "9M", "FY"):
        paid, face = fd.get("paid_up_equity_capital", pt, end), fd.get("face_value_per_share", pt, end)
        if paid and face:
            return paid / face
    return None


def compute_valuation(
    fd: FinData,
    isin: str,
    price: float | None,
    price_date: date | None,
    shares: float | None = None,
    price_history: Sequence[tuple[date, float]] = (),
    actual_growth: tuple[float | None, str] = (None, ""),
) -> list[MetricRecord]:
    b = fd.basis
    q = fd.latest_quarter("revenue")
    if q is None:
        return []
    names = ("market_cap", "pe_ttm", "pb", "ev", "ev_ebitda", "ev_ebitda_vs_peers", "fcf_yield", "earnings_yield",
             "pe_vs_own_history", "implied_growth", "implied_growth_gap")
    if price is None or price_date is None:
        return [metric(isin, n, None, q, "D", b, "x", "no price data") for n in names]
    if shares is None:
        shares = shares_from_capital(fd, q)
    if not shares:
        return [metric(isin, n, None, price_date, "D", b, "x", "share count unknown") for n in names]
    d = price_date
    mcap = price * shares
    out = [metric(isin, "market_cap", mcap, d, "D", b, "INR", price=price, shares=shares)]
    pat = fd.ttm("pat_owners", q).value
    pe = mcap / pat if pat and pat > 0 else None
    pe_why = None if pe is not None else ("loss-making (TTM profit <= 0)" if pat is not None else "no TTM profit")
    out.append(metric(isin, "pe_ttm", pe, d, "D", b, "x", pe_why))
    out.append(metric(isin, "earnings_yield", None if pat is None else pat / mcap * 100, d, "D", b, "pct"))
    bs_dates = fd.bs_dates("total_assets")
    bs_end = bs_dates[-1] if bs_dates else None
    eq = fd.bs("equity", bs_end) if bs_end else None
    out.append(metric(isin, "pb", safe_div(mcap, eq if eq and eq > 0 else None), d, "D", b, "x",
                      None if eq else "no equity data"))
    financial = fd.template in (AccountingTemplate.BANK.value, AccountingTemplate.NBFC.value)
    if financial:
        for n in ("ev", "ev_ebitda", "ev_ebitda_vs_peers"):
            out.append(metric(isin, n, None, d, "D", b, "x", f"not meaningful for {fd.template}"))
    else:
        ev = None
        if bs_end is not None and fd.bs("total_debt", bs_end) is not None:
            ev = mcap + (fd.bs("net_debt", bs_end) or fd.bs("total_debt", bs_end) or 0.0) + (
                fd.bs("non_controlling_interest_bs", bs_end) or 0.0)
        out.append(metric(isin, "ev", ev, d, "D", b, "INR", None if ev is not None else "no balance-sheet debt data"))
        ebitda = fd.ttm("ebitda", q).value
        evx = safe_div(ev, ebitda if ebitda and ebitda > 0 else None)
        why = None if evx is not None else ("EBITDA <= 0" if ebitda is not None else "no TTM EBITDA")
        out.append(metric(isin, "ev_ebitda", evx, d, "D", b, "x", why))
        out.append(metric(isin, "ev_ebitda_vs_peers", evx, d, "D", b, "x", why))
    # Lenders: loan growth runs through operating cash flow, so FCF is not meaningful.
    fcf = fd.ttm("fcf", bs_end).value if bs_end and not financial else None
    fcf_why = f"not meaningful for {fd.template}" if financial else "no TTM free cash flow"
    out.append(metric(isin, "fcf_yield", None if fcf is None else fcf / mcap * 100, d, "D", b, "pct",
                      None if fcf is not None else fcf_why))

    # own history of P/E at quarter ends
    hist = []
    prices = sorted(price_history)
    for qe in fd.quarter_ends("revenue"):
        t = fd.ttm("pat_owners", qe).value
        px = next((p for dd, p in reversed(prices) if qe - timedelta(days=10) <= dd <= qe), None)
        old_shares = shares_from_capital(fd, qe)  # prices are not adjusted: today's count is wrong before a split
        if t and t > 0 and px and old_shares:
            hist.append(px * old_shares / t)
    pct = own_history_percentile(pe, hist)
    out.append(metric(isin, "pe_vs_own_history", pct, d, "D", b, "pct",
                      None if pct is not None else f"needs P/E and 8 history points, have {len(hist)}", points=len(hist)))

    base, base_kind = (fcf, "fcf") if fcf and fcf > 0 else (pat, "pat")
    g = reverse_dcf(mcap, base, **DCF_ASSUMPTIONS) if base and base > 0 else None
    out.append(metric(isin, "implied_growth", None if g is None else g * 100, d, "D", b, "pct",
                      None if g is not None else "base cash flow <= 0 or growth outside -50..100 %",
                      base=base_kind, **DCF_ASSUMPTIONS))
    act, act_src = actual_growth
    gap = None if g is None or act is None else act - g * 100
    out.append(metric(isin, "implied_growth_gap", gap, d, "D", b, "pct",
                      None if gap is not None else "implied or actual growth missing", actual_source=act_src or None))
    return out
