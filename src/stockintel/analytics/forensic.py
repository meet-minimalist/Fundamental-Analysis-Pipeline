"""Forensic scores: Piotroski F, Beneish M (8 variables), Altman Z'' (emerging markets), Sloan accruals.

All functions take ``YearData`` snapshots (fiscal-year flows + balance sheet at year end) and
return ``(value, meta)``. When an input is missing the value is ``None`` and ``meta["reason"]``
lists what is missing - never a guessed number. The scores are for the corporate template;
for banks and NBFCs they are "not applicable".

Inputs per year (keys of ``YearData``): revenue, cogs, pat, cfo, ebit, depreciation, sga,
total_assets, current_assets, current_liabilities, ppe, investments, receivables,
lt_debt, total_liabilities, equity, retained_earnings, shares.

Formulas
* Piotroski F (0-9): ROA > 0; CFO > 0; ROA up; CFO > PAT; long-term debt / assets down;
  current ratio up; shares not increased; gross margin up; asset turnover up.
  ROA and turnover use year-end total assets (so two balance sheets are enough).
* Beneish M = -4.84 + 0.920 DSRI + 0.528 GMI + 0.404 AQI + 0.892 SGI + 0.115 DEPI
  - 0.172 SGAI + 4.679 TATA - 0.327 LVGI.  SG&A proxy = employee cost + other expenses
  (Indian P&L has no SG&A line). TATA = (PAT - CFO) / total assets.
* Altman Z'' = 3.25 + 6.56 X1 + 3.26 X2 + 6.72 X3 + 1.05 X4; X1 = (CA - CL)/TA,
  X2 = retained earnings (other equity) / TA, X3 = EBIT / TA, X4 = book equity / total liabilities.
* Sloan accruals = (PAT - CFO) / average total assets.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from stockintel.analytics.timeseries import FinData, metric
from stockintel.core.contracts import AccountingTemplate, MetricRecord
from stockintel.core.periods import add_months

YearData = dict[str, float | None]


def _need(data: dict[str, YearData], keys: dict[str, list[str]]) -> list[str]:
    return [f"{year}.{k}" for year, ks in keys.items() for k in ks if data[year].get(k) is None]


def piotroski(cur: YearData, prev: YearData) -> tuple[int | None, dict[str, Any]]:
    need = ["pat", "cfo", "total_assets", "lt_debt", "current_assets", "current_liabilities", "shares",
            "revenue", "cogs"]
    missing = _need({"cur": cur, "prev": prev}, {"cur": need, "prev": need})
    if missing:
        return None, {"reason": "insufficient data", "missing": missing}
    roa_c, roa_p = cur["pat"] / cur["total_assets"], prev["pat"] / prev["total_assets"]
    tests = {
        "roa_positive": roa_c > 0,
        "cfo_positive": cur["cfo"] > 0,
        "roa_improved": roa_c > roa_p,
        "cfo_above_pat": cur["cfo"] > cur["pat"],
        "leverage_down": cur["lt_debt"] / cur["total_assets"] < prev["lt_debt"] / prev["total_assets"]
        or (cur["lt_debt"] == 0 and prev["lt_debt"] == 0),
        "current_ratio_up": (cur["current_assets"] / cur["current_liabilities"])
        > (prev["current_assets"] / prev["current_liabilities"]),
        "no_dilution": cur["shares"] <= prev["shares"],
        "gross_margin_up": (cur["revenue"] - cur["cogs"]) / cur["revenue"] > (prev["revenue"] - prev["cogs"]) / prev["revenue"],
        "asset_turnover_up": cur["revenue"] / cur["total_assets"] > prev["revenue"] / prev["total_assets"],
    }
    return sum(tests.values()), {"tests": tests}


BENEISH_COEF = {"const": -4.84, "dsri": 0.920, "gmi": 0.528, "aqi": 0.404, "sgi": 0.892, "depi": 0.115,
                "sgai": -0.172, "tata": 4.679, "lvgi": -0.327}


#: Other assets below this share of total assets (in both years) give no asset-quality signal.
MIN_ASSET_SHARE = 0.05


def beneish(cur: YearData, prev: YearData) -> tuple[float | None, dict[str, Any]]:
    need = ["revenue", "cogs", "receivables", "current_assets", "ppe", "total_assets", "depreciation", "sga",
            "current_liabilities", "lt_debt"]
    missing = _need({"cur": cur, "prev": prev}, {"cur": need + ["pat", "cfo"], "prev": need})
    if missing:
        return None, {"reason": "insufficient data", "missing": missing}
    try:
        gm_c = (cur["revenue"] - cur["cogs"]) / cur["revenue"]
        gm_p = (prev["revenue"] - prev["cogs"]) / prev["revenue"]
        inv_c, inv_p = cur.get("investments") or 0.0, prev.get("investments") or 0.0
        aq_c = 1 - (cur["current_assets"] + cur["ppe"] + inv_c) / cur["total_assets"]
        aq_p = 1 - (prev["current_assets"] + prev["ppe"] + inv_p) / prev["total_assets"]
        dep_c = cur["depreciation"] / (cur["depreciation"] + cur["ppe"])
        dep_p = prev["depreciation"] / (prev["depreciation"] + prev["ppe"])
        v = {
            "dsri": (cur["receivables"] / cur["revenue"]) / (prev["receivables"] / prev["revenue"]),
            "gmi": gm_p / gm_c,
            # a ratio of two very small shares has no meaning: neutral value
            "aqi": 1.0 if max(aq_c, aq_p) < MIN_ASSET_SHARE or aq_p <= 0 else aq_c / aq_p,
            "sgi": cur["revenue"] / prev["revenue"],
            "depi": dep_p / dep_c,
            "sgai": (cur["sga"] / cur["revenue"]) / (prev["sga"] / prev["revenue"]),
            "tata": (cur["pat"] - cur["cfo"]) / cur["total_assets"],
            "lvgi": ((cur["current_liabilities"] + cur["lt_debt"]) / cur["total_assets"])
            / ((prev["current_liabilities"] + prev["lt_debt"]) / prev["total_assets"]),
        }
    except ZeroDivisionError:
        return None, {"reason": "a denominator is zero"}
    m = BENEISH_COEF["const"] + sum(BENEISH_COEF[k] * v[k] for k in v)
    return m, {"components": {k: round(x, 6) for k, x in v.items()}, "sga_proxy": "employee + other expenses"}


def altman_z2(cur: YearData) -> tuple[float | None, dict[str, Any]]:
    need = ["current_assets", "current_liabilities", "total_assets", "retained_earnings", "ebit", "equity",
            "total_liabilities"]
    missing = _need({"cur": cur}, {"cur": need})
    if missing:
        return None, {"reason": "insufficient data", "missing": missing}
    if not cur["total_assets"] or not cur["total_liabilities"]:
        return None, {"reason": "total assets or liabilities is zero"}
    ta = cur["total_assets"]
    x = {
        "x1": (cur["current_assets"] - cur["current_liabilities"]) / ta,
        "x2": cur["retained_earnings"] / ta,
        "x3": cur["ebit"] / ta,
        "x4": cur["equity"] / cur["total_liabilities"],
    }
    z = 3.25 + 6.56 * x["x1"] + 3.26 * x["x2"] + 6.72 * x["x3"] + 1.05 * x["x4"]
    zone = "safe" if z > 5.85 else ("grey" if z >= 4.35 else "distress")  # 3.25-shifted cut-offs
    return z, {"components": {k: round(val, 6) for k, val in x.items()}, "zone": zone}


def sloan_accruals(cur: YearData, prev: YearData | None) -> tuple[float | None, dict[str, Any]]:
    missing = _need({"cur": cur}, {"cur": ["pat", "cfo", "total_assets"]})
    if missing:
        return None, {"reason": "insufficient data", "missing": missing}
    prev_ta = (prev or {}).get("total_assets")
    avg = (cur["total_assets"] + prev_ta) / 2 if prev_ta else cur["total_assets"]
    return (cur["pat"] - cur["cfo"]) / avg, {"avg_assets": "average" if prev_ta else "closing"}


def year_data(fd: FinData, fy_end: date) -> YearData:
    """Fiscal-year snapshot from FinData (flows for the year, balance sheet at year end)."""
    def fl(item: str) -> float | None:
        return fd.fy(item, fy_end).value

    def bs(item: str) -> float | None:
        return fd.bs(item, fy_end)

    emp, oth = fl("employee_benefit_expense"), fl("other_expenses")
    paid_up, face = fd.get("paid_up_equity_capital", "FY", fy_end), fd.get("face_value_per_share", "FY", fy_end)
    lt_debt = bs("non_current_borrowings")
    if lt_debt is None and bs("total_debt") is not None:
        lt_debt = bs("total_debt")
    # Current investments are already in current assets: do not count them twice. Long-term deposits and
    # loans are financial assets too, not deferred costs.
    inv = sum(bs(k) or 0.0 for k in ("non_current_investments", "investments_equity_method",
                                     "other_non_current_financial_assets", "non_current_loans"))
    return {
        "revenue": fl("revenue"), "cogs": fl("cogs"), "pat": fl("pat"), "cfo": fl("cash_from_operations"),
        "ebit": fl("ebit"), "depreciation": fl("depreciation_amortisation"),
        "sga": None if emp is None or oth is None else emp + oth,
        "total_assets": bs("total_assets"), "current_assets": bs("current_assets"),
        "current_liabilities": bs("current_liabilities"), "ppe": bs("property_plant_equipment"),
        "investments": inv, "receivables": bs("trade_receivables"), "lt_debt": lt_debt,
        "total_liabilities": bs("total_liabilities"), "equity": bs("total_equity") or bs("equity"),
        "retained_earnings": bs("other_equity"),
        "shares": paid_up / face if paid_up and face else None,
    }


def compute_forensic(fd: FinData, isin: str) -> list[MetricRecord]:
    b = fd.basis
    fys = fd.fy_ends("revenue")
    names = ("piotroski_f", "beneish_m", "altman_z", "sloan_accruals")
    if not fys:
        q = fd.latest_quarter("revenue")
        return [metric(isin, n, None, q, "FY", b, "score", "no fiscal-year data") for n in names] if q else []
    end = fys[-1]
    if fd.template != AccountingTemplate.CORPORATE.value:
        return [metric(isin, n, None, end, "FY", b, "score", f"not applicable for {fd.template} template")
                for n in names]
    cur, prev = year_data(fd, end), year_data(fd, add_months(end, -12))
    out = []
    for name, (v, meta) in (
        ("piotroski_f", piotroski(cur, prev)),
        ("beneish_m", beneish(cur, prev)),
        ("altman_z", altman_z2(cur)),
        ("sloan_accruals", sloan_accruals(cur, prev)),
    ):
        reason = meta.pop("reason", None)
        out.append(metric(isin, name, None if v is None else float(v), end, "FY", b, "score", reason, **meta))
    return out
