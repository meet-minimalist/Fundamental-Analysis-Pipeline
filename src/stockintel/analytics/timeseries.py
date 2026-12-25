"""Time-series assembly from ``FinancialFactRecord`` lists: quarter, TTM and fiscal-year values.

``FinData`` holds the whole-company values of one basis (standalone or consolidated) and
answers:

* ``quarter(item, qend)``  - quarter value; derived when not filed directly:
  Q2 = H1 - Q1, Q3 = 9M - H1 (or 9M - Q1 - Q2), Q4 = FY - 9M (or FY - H1 - Q3).
* ``ttm(item, end)``       - sum of the last 4 quarters; else ``H + FY(prev) - H(prev year)``
  (or the same with 9M), which is how half-yearly cash flows get a TTM value.
* ``fy(item, fy_end)``     - fiscal-year value; else the sum of its 4 quarters.
* ``bs(item, date)``       - balance-sheet value at a date.

Derived line items (same period as their inputs; computed for every period present):

* ``revenue``      corporate / NBFC: revenue_from_operations; bank: total_income
* ``cogs``         cost_of_materials_consumed + purchases_stock_in_trade + changes_in_inventories
* ``ebitda``       revenue_from_operations - (total_expenses - finance_costs - depreciation_amortisation)
                   (operating: excludes other income and exceptional items)
* ``ebit``         profit_before_exceptional_items + finance_costs
* ``pat``          profit_after_tax;  ``pat_owners``: profit_attributable_owners, else pat (a filed
                   0 with non-zero pat counts as not reported: many filers leave the split at 0)
* ``nii``          interest_earned - finance_costs (NBFC) / - interest_expended (bank)
* ``opex``         employee + depreciation + other expenses (+ fees and commission expense)
* ``capex``        purchase_of_ppe + purchase_of_intangibles (+ under development); investment
                   property is left out (filers often tag financial investments there)
* ``fcf``          cash_from_operations - capex
* ``total_debt``   all borrowings: non-current, current, debt securities, borrowings,
                   deposits (NBFC), subordinated liabilities (leases excluded)
* ``equity``       equity_attributable_owners, else total_equity, else capital + other equity
* ``cash_like``    cash_and_equivalents + other_bank_balances + current_investments
* ``net_debt``     total_debt - cash_like

Growth helpers: ``growth(cur, prev)`` uses ``abs(prev)`` as base (so a smaller loss is
positive growth) and gives None for a zero base. ``cagr(start, end, years)`` gives None with a
reason when a value is zero or negative (a CAGR is not defined there).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd

from stockintel.core.contracts import AccountingTemplate, FinancialFactRecord, MetricRecord
from stockintel.core.periods import (
    add_months,
    fiscal_quarter,
    fiscal_year,
    fiscal_year_end,
    previous_quarter_end,
    quarter_end,
)

FLOW_STATEMENTS = ("pl", "cf")
NON_ADDITIVE = {
    "eps_basic", "eps_diluted", "eps_basic_continuing", "eps_diluted_continuing", "face_value_per_share",
    "paid_up_equity_capital", "reserves_excluding_revaluation", "cash_and_equivalents_cf",
}


def facts_to_frame(facts: Iterable[FinancialFactRecord | dict[str, Any]]) -> pd.DataFrame:
    rows = []
    for f in facts:
        d = f.model_dump() if hasattr(f, "model_dump") else dict(f)
        v = d.get("value")
        d["value"] = float(v) if v is not None else None
        rows.append(d)
    cols = ["period_end", "period_type", "basis", "statement", "line_item", "dimension", "value", "unit"]
    if not rows:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(rows)
    for c in cols:
        if c not in df:
            df[c] = "" if c == "dimension" else None
    df["dimension"] = df["dimension"].fillna("")
    return df


def choose_basis(df: pd.DataFrame) -> str | None:
    """Consolidated when it has P&L data for the latest period that standalone has; else the basis with
    more P&L periods."""
    pl = df[(df["statement"] == "pl") & (df["dimension"] == "")]
    if pl.empty:
        return None
    periods = pl.groupby("basis")["period_end"].agg(["max", "nunique"])
    if "consolidated" in periods.index and (
        "standalone" not in periods.index or periods.loc["consolidated", "max"] >= periods.loc["standalone", "max"]
    ):
        return "consolidated"
    return str(periods.sort_values(["max", "nunique"]).index[-1])


@dataclass
class Val:
    value: float | None
    how: str = ""


def growth(cur: float | None, prev: float | None) -> tuple[float | None, str | None]:
    """Growth in percent with ``abs(prev)`` as base."""
    if cur is None or prev is None:
        return None, "missing value"
    if prev == 0:
        return None, "zero base"
    return (cur - prev) / abs(prev) * 100.0, ("negative base" if prev < 0 else None)


def cagr(start: float | None, end: float | None, years: float) -> tuple[float | None, str | None]:
    """Compound annual growth in percent; None when a value is missing, zero or negative."""
    if start is None or end is None:
        return None, "missing value"
    if start <= 0 or end <= 0:
        return None, "CAGR undefined: start or end value is zero or negative"
    return ((end / start) ** (1.0 / years) - 1.0) * 100.0, None


def safe_div(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


def metric(
    isin: str, name: str, value: float | None, period_end: date, period_type: str, basis: str,
    unit: str, reason: str | None = None, **meta: Any,
) -> MetricRecord:
    """Build a MetricRecord; a None value always carries a reason in ``meta``."""
    m: dict[str, Any] = {"unit": unit, **{k: v for k, v in meta.items() if v is not None}}
    if value is not None and (isinstance(value, float) and (math.isnan(value) or math.isinf(value))):
        value, reason = None, reason or "not a finite number"
    if value is None:
        m["reason"] = reason or "insufficient data"
    return MetricRecord(isin=isin, period_end=period_end, period_type=period_type, basis=basis, metric=name[:64],
                        value=None if value is None else round(float(value), 6), meta=m)


#: Cash spent on fixed assets. A purchase cannot be negative.
PURCHASE_ITEMS = frozenset({"purchase_of_ppe", "purchase_of_intangibles", "purchase_of_intangibles_under_development"})


class FinData:
    """Whole-company values of one company and one basis."""

    def __init__(
        self,
        facts: Iterable[FinancialFactRecord | dict[str, Any]] | pd.DataFrame,
        basis: str | None = None,
        template: str = AccountingTemplate.CORPORATE.value,
        fy_end_month: int = 3,
    ):
        df = facts if isinstance(facts, pd.DataFrame) else facts_to_frame(facts)
        self.template = template
        self.fy_end_month = fy_end_month
        self.basis = basis or choose_basis(df) or "standalone"
        parent_dividends = self._parent_dividends(df)
        df = df[df["basis"] == self.basis] if not df.empty else df
        self._v: dict[tuple[str, str, date], float] = {}
        self.segments: dict[tuple[str, str, date], dict[str, float]] = defaultdict(dict)
        self._stmt: dict[str, str] = {}
        for r in df.itertuples(index=False):
            if r.value is None or (isinstance(r.value, float) and math.isnan(r.value)):
                continue
            pe = r.period_end if isinstance(r.period_end, date) else pd.Timestamp(r.period_end).date()
            if r.dimension:
                if r.statement == "segment":
                    self.segments[(r.line_item, r.period_type, pe)][r.dimension] = float(r.value)
                continue
            value = float(r.value)
            if r.line_item in PURCHASE_ITEMS:
                value = abs(value)  # the taxonomy wants a positive outflow, but some filers write a minus sign
            self._v[(r.line_item, r.period_type, pe)] = value
            self._stmt[r.line_item] = r.statement
        for key, paid in parent_dividends.items():
            if key in self._v and abs(self._v[key]) < paid:
                self._v[key] = paid
        self._derive()

    def _parent_dividends(self, df: pd.DataFrame) -> dict[tuple[str, str, date], float]:
        """Dividends of the parent company. The group pays at least this amount, but some filers put only the
        dividends of subsidiaries in the consolidated cash flow."""
        if df.empty or self.basis != "consolidated":
            return {}
        own = df[(df["basis"] == "standalone") & (df["line_item"] == "dividends_paid") & df["value"].notna()]
        return {("dividends_paid", r.period_type, r.period_end if isinstance(r.period_end, date)
                 else pd.Timestamp(r.period_end).date()): abs(float(r.value)) for r in own.itertuples(index=False)}

    # ------------------------------------------------------------------ raw access
    def get(self, item: str, ptype: str, end: date) -> float | None:
        return self._v.get((item, ptype, end))

    def has(self, item: str) -> bool:
        return any(k[0] == item for k in self._v)

    def periods(self, ptype: str, item: str | None = None) -> list[date]:
        return sorted({k[2] for k in self._v if k[1] == ptype and (item is None or k[0] == item)})

    @property
    def empty(self) -> bool:
        return not self._v

    # ------------------------------------------------------------------ derived items
    def _sum(self, ptype: str, end: date, required: list[str], optional: list[str] = (), signs: dict | None = None):
        signs = signs or {}
        total = 0.0
        for item in required:
            v = self.get(item, ptype, end)
            if v is None:
                return None
            total += signs.get(item, 1) * v
        for item in optional:
            total += signs.get(item, 1) * (self.get(item, ptype, end) or 0.0)
        return total

    def _first(self, ptype: str, end: date, items: list[str]) -> float | None:
        for item in items:
            v = self.get(item, ptype, end)
            if v is not None:
                return v
        return None

    def _derive(self) -> None:
        keys = {(k[1], k[2]) for k in self._v}
        bank = self.template == AccountingTemplate.BANK.value
        derived: dict[tuple[str, str, date], float] = {}
        for ptype, end in keys:
            def put(item: str, v: float | None, _pt: str = ptype, _end: date = end) -> None:
                if v is not None:
                    derived[(item, _pt, _end)] = v

            def g(item: str, _pt: str = ptype, _end: date = end) -> float | None:
                return self.get(item, _pt, _end)

            if ptype != "I":
                put("revenue", g("total_income") if bank else g("revenue_from_operations"))
                if any(g(i) is not None for i in ("cost_of_materials_consumed", "purchases_stock_in_trade")):
                    put("cogs", self._sum(ptype, end, [], ["cost_of_materials_consumed", "purchases_stock_in_trade",
                                                           "changes_in_inventories"]))
                if not bank:
                    put("ebitda", self._sum(ptype, end, ["revenue_from_operations", "total_expenses"],
                                            ["finance_costs", "depreciation_amortisation"],
                                            {"total_expenses": -1}))
                pbe = g("profit_before_exceptional_items")
                if pbe is None and g("profit_before_tax") is not None and not bank:
                    pbe = (g("profit_before_tax") or 0) - (g("exceptional_items") or 0)
                if pbe is not None and g("finance_costs") is not None:
                    put("ebit", pbe + g("finance_costs"))
                put("pat", g("profit_after_tax"))
                owners = g("profit_attributable_owners")
                if owners == 0 and g("profit_after_tax"):
                    owners = None  # many filers write 0 when they do not split profit; not a real zero
                put("pat_owners", owners if owners is not None else g("profit_after_tax"))
                if bank:
                    put("nii", self._sum(ptype, end, ["interest_earned", "interest_expended"], [],
                                         {"interest_expended": -1}))
                    put("opex", g("operating_expenses"))
                elif g("interest_earned") is not None and g("finance_costs") is not None:
                    put("nii", g("interest_earned") - g("finance_costs"))
                if not bank and g("employee_benefit_expense") is not None:
                    put("opex", self._sum(ptype, end, ["employee_benefit_expense"],
                                          ["depreciation_amortisation", "other_expenses", "fees_commission_expense"]))
                if g("purchase_of_ppe") is not None:
                    capex = self._sum(ptype, end, ["purchase_of_ppe"], ["purchase_of_intangibles",
                                      "purchase_of_intangibles_under_development"])
                    if not capex:
                        # a zero from a company with depreciation is a missing value; some filers write the net
                        # purchase as a negative sale
                        sale = g("proceeds_from_sale_of_ppe")
                        dep = g("depreciation_amortisation") or g("depreciation_cf")
                        capex = -sale if sale is not None and sale < 0 else (None if dep else capex)
                    put("capex", capex)
                    if g("cash_from_operations") is not None and capex is not None:
                        put("fcf", g("cash_from_operations") - capex)
            else:
                debt_items = ["non_current_borrowings", "current_borrowings", "debt_securities", "borrowings",
                              "subordinated_liabilities"]
                if self.template == AccountingTemplate.NBFC.value:
                    debt_items.append("deposits")
                if any(g(i) is not None for i in debt_items) and not bank:
                    put("total_debt", self._sum(ptype, end, [], debt_items))
                eq = self._first(ptype, end, ["equity_attributable_owners", "total_equity"])
                if eq is None and g("equity_share_capital") is not None and g("other_equity") is not None:
                    eq = g("equity_share_capital") + g("other_equity")
                put("equity", eq)
                if any(g(i) is not None for i in ("cash_and_equivalents", "other_bank_balances")):
                    put("cash_like", self._sum(ptype, end, [], ["cash_and_equivalents", "other_bank_balances",
                                                                "current_investments"]))
        self._v.update(derived)
        for item, ptype, _end in derived:
            self._stmt.setdefault(item, "bs" if ptype == "I" else "pl")
        for end in self.periods("I"):
            td, cl = self.get("total_debt", "I", end), self.get("cash_like", "I", end)
            if td is not None and cl is not None:
                self._v[("net_debt", "I", end)] = td - cl

    # ------------------------------------------------------------------ period logic
    def _additive(self, item: str) -> bool:
        return item not in NON_ADDITIVE and self._stmt.get(item) in FLOW_STATEMENTS

    def _qend(self, fy: int, q: int) -> date:
        return quarter_end(fy, q, self.fy_end_month)

    def quarter(self, item: str, qend: date) -> Val:
        direct = self.get(item, "Q", qend)
        if direct is not None:
            return Val(direct, "filed")
        if not self._additive(item):
            return Val(None)
        fy, q = fiscal_year(qend, self.fy_end_month), fiscal_quarter(qend, self.fy_end_month)
        g = self.get
        q1, q2, q3 = self._qend(fy, 1), self._qend(fy, 2), self._qend(fy, 3)
        options: list[tuple[str, list[tuple[int, str, str, date]]]] = []
        if q == 2:
            options = [("H - Q1", [(1, item, "H", qend), (-1, item, "Q", q1)])]
        elif q == 3:
            options = [("9M - H", [(1, item, "9M", qend), (-1, item, "H", q2)]),
                       ("9M - Q1 - Q2", [(1, item, "9M", qend), (-1, item, "Q", q1), (-1, item, "Q", q2)])]
        elif q == 4:
            options = [("FY - 9M", [(1, item, "FY", qend), (-1, item, "9M", q3)]),
                       ("FY - H - Q3", [(1, item, "FY", qend), (-1, item, "H", q2), (-1, item, "Q", q3)])]
        for how, parts in options:
            vals = [g(i, pt, e) for _, i, pt, e in parts]
            if all(v is not None for v in vals):
                return Val(sum(s * v for (s, *_), v in zip(parts, vals, strict=True)), how)
        if q == 3:  # Q2 itself may be derived
            nine, q1v, q2v = g(item, "9M", qend), g(item, "Q", q1), self.quarter(item, q2).value
            if nine is not None and q1v is not None and q2v is not None:
                return Val(nine - q1v - q2v, "9M - Q1 - Q2(derived)")
        return Val(None)

    def quarter_ends(self, item: str = "revenue") -> list[date]:
        """Quarter ends with a (filed or derived) value, ascending."""
        cands = set(self.periods("Q", item))
        for pt in ("H", "9M", "FY"):
            cands |= set(self.periods(pt, item))
        return sorted(d for d in cands if self.quarter(item, d).value is not None)

    def ttm(self, item: str, end: date) -> Val:
        fy, q = fiscal_year(end, self.fy_end_month), fiscal_quarter(end, self.fy_end_month)
        if q == 4 and self.get(item, "FY", end) is not None:
            return Val(self.get(item, "FY", end), "FY")
        qs, prev = [], end
        for _ in range(4):
            qs.append(self.quarter(item, prev).value)
            prev = previous_quarter_end(prev, self.fy_end_month)
        if all(v is not None for v in qs):
            return Val(sum(qs), "4 quarters")
        if self._additive(item):
            prev_fy_end = fiscal_year_end(fy - 1, self.fy_end_month)
            year_ago = add_months(end, -12)
            for pt in ("H", "9M"):
                cur, fyv, ago = self.get(item, pt, end), self.get(item, "FY", prev_fy_end), self.get(item, pt, year_ago)
                if cur is not None and fyv is not None and ago is not None:
                    return Val(cur + fyv - ago, f"{pt} + FY(prev) - {pt}(prev)")
        return Val(None)

    def fy(self, item: str, fy_end: date) -> Val:
        direct = self.get(item, "FY", fy_end)
        if direct is not None:
            return Val(direct, "filed")
        if not self._additive(item):
            return Val(None)
        fy = fiscal_year(fy_end, self.fy_end_month)
        qs = [self.quarter(item, self._qend(fy, q)).value for q in range(1, 5)]
        if all(v is not None for v in qs):
            return Val(sum(qs), "4 quarters")
        return Val(None)

    def fy_ends(self, item: str = "revenue") -> list[date]:
        ends = {fiscal_year_end(fiscal_year(d, self.fy_end_month), self.fy_end_month) for d in self.quarter_ends(item)}
        ends |= set(self.periods("FY", item))
        return sorted(e for e in ends if self.fy(item, e).value is not None)

    def bs(self, item: str, end: date) -> float | None:
        return self.get(item, "I", end)

    def bs_dates(self, item: str = "total_assets") -> list[date]:
        return self.periods("I", item)

    def avg_bs(self, item: str, end: date) -> tuple[float | None, str]:
        """Average of the value at ``end`` and 12 months earlier; closing value when the opening one is missing."""
        close = self.bs(item, end)
        if close is None:
            return None, "missing"
        opening = self.bs(item, add_months(end, -12))
        if opening is None:
            return close, "closing"
        return (close + opening) / 2.0, "average"

    def latest_quarter(self, item: str = "revenue") -> date | None:
        """Latest quarter end with a quarter value; else the latest filed H / 9M / FY end."""
        q = self.quarter_ends(item)
        if q:
            others = [d for pt in ("H", "9M", "FY") for d in self.periods(pt, item) if d > q[-1]]
            return max([q[-1], *others])
        filed = [d for pt in ("H", "9M", "FY") for d in self.periods(pt, item)]
        return max(filed) if filed else None


def to_decimal(v: float | None) -> Decimal | None:
    return None if v is None else Decimal(str(v))
