"""Profitability, return, leverage, working-capital and cash-flow ratios.

Units: ``pct`` = percent, ``x`` = multiple, ``days``, ``INR``. Flow values are TTM at the
latest balance-sheet date (or latest quarter); averages of balance-sheet items use the value
12 months earlier when it exists (``meta.avg`` = "average" or "closing").

Corporate template
* ``gross_margin_ttm``      (revenue - cogs) / revenue
* ``ebitda_margin_ttm``     ebitda / revenue;  ``ebitda_margin_q`` latest quarter
* ``pat_margin_ttm``        pat / revenue
* ``roe``                   pat_owners TTM / average equity (owners)
* ``roce``                  ebit TTM / average (equity + total_debt)
* ``roce_fy`` per fiscal year and ``roce_3y_avg`` (needs 3 fiscal years)
* ``roa``                   pat TTM / average total assets
* ``debt_to_equity``        total_debt / equity        [I]
* ``net_debt``              total_debt - cash_like     [I] (INR)
* ``interest_coverage``     ebit TTM / finance_costs TTM (None when there are no finance costs)
* ``receivable_days``       trade_receivables / revenue TTM x 365
* ``inventory_days``        inventories / cogs TTM x 365
* ``payable_days``          trade_payables / cogs TTM x 365
* ``cash_conversion_cycle`` receivable + inventory - payable days
* ``cfo_to_ebitda``, ``cfo_to_pat``, ``fcf``, ``capex_to_sales`` on TTM cash flows
* ``cfo_to_ebitda_3y``      sum of 3 fiscal years' CFO / sum of EBITDA
* ``other_income_share_pbt`` other income / PBT (None when PBT <= 0)
* ``effective_tax_rate``    total tax / PBT (None when PBT <= 0)
* ``margin_stability_5y``   1 / (1 + standard deviation of quarterly EBITDA margin in points),
                            over up to 20 quarters (needs 8)

NBFC / bank template
* ``nim_proxy``             nii TTM / average loans
* ``cost_to_income``        opex / (nii + fee income + other income)
* ``credit_cost``           impairment (NBFC) or provisions (bank) TTM / average loans
* ``gnpa_pct``, ``nnpa_pct``, ``cet1_ratio``, ``capital_adequacy_ratio`` when the filing has them
* ``roe``, ``roa``, ``pat_margin_ttm``, ``debt_to_equity`` (NBFC), ``loan_growth_yoy``
"""

from __future__ import annotations

import statistics
from datetime import date

from stockintel.analytics.timeseries import FinData, growth, metric, safe_div
from stockintel.core.contracts import AccountingTemplate, MetricRecord
from stockintel.core.periods import add_months


def _pct(v: float | None) -> float | None:
    return None if v is None else v * 100.0


def _ref_date(fd: FinData) -> tuple[date | None, date | None]:
    """(latest quarter end with revenue, latest balance-sheet date)."""
    return fd.latest_quarter("revenue"), (fd.bs_dates("total_assets") or [None])[-1]


def compute_ratios(fd: FinData, isin: str) -> list[MetricRecord]:
    if fd.template in (AccountingTemplate.BANK.value, AccountingTemplate.NBFC.value):
        return _financial_ratios(fd, isin)
    return _corporate_ratios(fd, isin)


def _returns(fd: FinData, isin: str, bs_end: date, out: list[MetricRecord], with_roce: bool = True) -> None:
    b = fd.basis
    pat_o = fd.ttm("pat_owners", bs_end)
    eq, eq_how = fd.avg_bs("equity", bs_end)
    out.append(metric(isin, "roe", _pct(safe_div(pat_o.value, eq)), bs_end, "TTM", b, "pct",
                      None if pat_o.value is not None else "no TTM profit", avg=eq_how))
    pat = fd.ttm("pat", bs_end)
    ta, ta_how = fd.avg_bs("total_assets", bs_end)
    out.append(metric(isin, "roa", _pct(safe_div(pat.value, ta)), bs_end, "TTM", b, "pct",
                      None if pat.value is not None else "no TTM profit", avg=ta_how))
    if with_roce:
        ebit = fd.ttm("ebit", bs_end)
        ce = _capital_employed(fd, bs_end)
        out.append(metric(isin, "roce", _pct(safe_div(ebit.value, ce[0])), bs_end, "TTM", b, "pct",
                          None if ebit.value is not None else "no TTM EBIT", avg=ce[1]))


def _capital_employed(fd: FinData, end: date) -> tuple[float | None, str]:
    def ce(d: date) -> float | None:
        eq = fd.bs("total_equity", d) or fd.bs("equity", d)
        if eq is None:
            return None
        return eq + (fd.bs("total_debt", d) or 0.0)

    close = ce(end)
    if close is None:
        return None, "missing"
    opening = ce(add_months(end, -12))
    return ((close + opening) / 2.0, "average") if opening is not None else (close, "closing")


#: Below this share of revenue the material cost is only incidental (service companies).
MIN_COGS_SHARE = 0.10
SERVICE = "material cost is below 10% of revenue (service company)"
#: Below this share of total assets the company is not a lender (for example an asset manager).
MIN_LOAN_SHARE = 0.10


def _material_cogs(cogs: float | None, revenue: float | None) -> float | None:
    return cogs if cogs is not None and revenue and revenue > 0 and cogs >= MIN_COGS_SHARE * revenue else None


def _corporate_ratios(fd: FinData, isin: str) -> list[MetricRecord]:
    out: list[MetricRecord] = []
    b = fd.basis
    q, bs_end = _ref_date(fd)
    if q is None:
        return out
    rev, ebitda, pat = fd.ttm("revenue", q), fd.ttm("ebitda", q), fd.ttm("pat", q)
    cogs = fd.ttm("cogs", q)
    cg = _material_cogs(cogs.value, rev.value)
    gm = None if cg is None else rev.value - cg
    out.append(metric(isin, "gross_margin_ttm", _pct(safe_div(gm, rev.value)), q, "TTM", b, "pct",
                      SERVICE if cogs.value is not None else "no cost of goods data"))
    out.append(metric(isin, "ebitda_margin_ttm", _pct(safe_div(ebitda.value, rev.value)), q, "TTM", b, "pct",
                      None if rev.value is not None else "no TTM revenue (needs 4 quarters)"))
    out.append(metric(isin, "ebitda_margin_q", _pct(safe_div(fd.quarter("ebitda", q).value, fd.quarter("revenue", q).value)),
                      q, "Q", b, "pct"))
    out.append(metric(isin, "pat_margin_ttm", _pct(safe_div(pat.value, rev.value)), q, "TTM", b, "pct",
                      None if rev.value is not None else "no TTM revenue (needs 4 quarters)"))
    pbt, oi, tax = fd.ttm("profit_before_tax", q), fd.ttm("other_income", q), fd.ttm("total_tax", q)
    pos_pbt = pbt.value if pbt.value is not None and pbt.value > 0 else None
    why = "PBT is zero or negative" if pbt.value is not None and pbt.value <= 0 else None
    out.append(metric(isin, "other_income_share_pbt", _pct(safe_div(oi.value, pos_pbt)), q, "TTM", b, "pct", why))
    out.append(metric(isin, "effective_tax_rate", _pct(safe_div(tax.value, pos_pbt)), q, "TTM", b, "pct", why))
    ebit, fin = fd.ttm("ebit", q), fd.ttm("finance_costs", q)
    ic_why = "no finance costs" if fin.value == 0 else None
    out.append(metric(isin, "interest_coverage", safe_div(ebit.value, fin.value), q, "TTM", b, "x", ic_why))

    # margin stability
    margins = []
    for d in fd.quarter_ends("revenue")[-20:]:
        m = safe_div(fd.quarter("ebitda", d).value, fd.quarter("revenue", d).value)
        if m is not None:
            margins.append(m * 100.0)
    if len(margins) >= 8:
        sd = statistics.pstdev(margins)
        out.append(metric(isin, "margin_stability_5y", 1.0 / (1.0 + sd), q, "TTM", b, "score",
                          stdev_pct_points=round(sd, 4), quarters=len(margins)))
    else:
        out.append(metric(isin, "margin_stability_5y", None, q, "TTM", b, "score",
                          f"needs 8 quarters of EBITDA margin, have {len(margins)}"))

    if bs_end is not None:
        _returns(fd, isin, bs_end, out)
        debt, eq = fd.bs("total_debt", bs_end), fd.bs("equity", bs_end)
        out.append(metric(isin, "debt_to_equity", safe_div(debt, eq), bs_end, "I", b, "x",
                          None if debt is not None else "no borrowings data"))
        out.append(metric(isin, "net_debt", fd.bs("net_debt", bs_end), bs_end, "I", b, "INR"))
        rev_b, cogs_b = fd.ttm("revenue", bs_end).value, fd.ttm("cogs", bs_end).value
        no_cogs = SERVICE if cogs_b else "no TTM cogs"
        cogs_b = _material_cogs(cogs_b, rev_b)
        rd = _days(fd.bs("trade_receivables", bs_end), rev_b)
        idays = _days(fd.bs("inventories", bs_end), cogs_b)
        pdays = _days(fd.bs("trade_payables", bs_end), cogs_b)
        out.append(metric(isin, "receivable_days", rd, bs_end, "TTM", b, "days", None if rev_b else "no TTM revenue"))
        out.append(metric(isin, "inventory_days", idays, bs_end, "TTM", b, "days", None if cogs_b else no_cogs))
        out.append(metric(isin, "payable_days", pdays, bs_end, "TTM", b, "days", None if cogs_b else no_cogs))
        ccc = None if None in (rd, idays, pdays) else rd + idays - pdays
        out.append(metric(isin, "cash_conversion_cycle", ccc, bs_end, "TTM", b, "days"))
        cfo, capex, fcf = fd.ttm("cash_from_operations", bs_end), fd.ttm("capex", bs_end), fd.ttm("fcf", bs_end)
        e_b, p_b = fd.ttm("ebitda", bs_end).value, fd.ttm("pat", bs_end).value
        no_cf = None if cfo.value is not None else "no TTM cash flow (needs H/FY of this and last year)"
        out.append(metric(isin, "cfo_to_ebitda", safe_div(cfo.value, e_b if e_b and e_b > 0 else None), bs_end,
                          "TTM", b, "x", no_cf, how=cfo.how or None))
        out.append(metric(isin, "cfo_to_pat", safe_div(cfo.value, p_b if p_b and p_b > 0 else None), bs_end,
                          "TTM", b, "x", no_cf))
        out.append(metric(isin, "fcf", fcf.value, bs_end, "TTM", b, "INR", no_cf))
        out.append(metric(isin, "capex_to_sales", _pct(safe_div(capex.value, rev_b)), bs_end, "TTM", b, "pct", no_cf))

    # per fiscal year: ROCE and CFO/EBITDA, 3-year aggregates
    fys = fd.fy_ends("revenue")
    roces, cfos, ebitdas = [], [], []
    for fy_end in fys:
        ce = _capital_employed(fd, fy_end)
        r = _pct(safe_div(fd.fy("ebit", fy_end).value, ce[0]))
        out.append(metric(isin, "roce_fy", r, fy_end, "FY", b, "pct", avg=ce[1]))
        if r is not None:
            roces.append(r)
        cfos.append(fd.fy("cash_from_operations", fy_end).value)
        ebitdas.append(fd.fy("ebitda", fy_end).value)
    last = fys[-1] if fys else q
    if len(roces) >= 3:
        out.append(metric(isin, "roce_3y_avg", sum(roces[-3:]) / 3, last, "FY", b, "pct"))
    else:
        out.append(metric(isin, "roce_3y_avg", None, last, "FY", b, "pct", f"needs 3 fiscal years, have {len(roces)}"))
    c3, e3 = cfos[-3:], ebitdas[-3:]
    if len(c3) == 3 and None not in c3 and None not in e3 and sum(e3) > 0:
        out.append(metric(isin, "cfo_to_ebitda_3y", sum(c3) / sum(e3), last, "FY", b, "x"))
    else:
        out.append(metric(isin, "cfo_to_ebitda_3y", None, last, "FY", b, "x", "needs 3 fiscal years of CFO and EBITDA"))
    return out


def _days(balance: float | None, flow: float | None) -> float | None:
    v = safe_div(balance, flow)
    return None if v is None else v * 365.0


def _financial_ratios(fd: FinData, isin: str) -> list[MetricRecord]:
    out: list[MetricRecord] = []
    b = fd.basis
    bank = fd.template == AccountingTemplate.BANK.value
    q, bs_end = _ref_date(fd)
    if q is None:
        return out
    rev, pat = fd.ttm("revenue", q), fd.ttm("pat", q)
    out.append(metric(isin, "pat_margin_ttm", _pct(safe_div(pat.value, rev.value)), q, "TTM", b, "pct",
                      None if rev.value is not None else "no TTM revenue (needs 4 quarters)"))
    nii, opex = fd.ttm("nii", q).value, fd.ttm("opex", q).value
    fee, oi = fd.ttm("fees_commission_income", q).value, fd.ttm("other_income", q).value
    fin_cost = fd.ttm("finance_costs", q).value
    if bank:
        income = None if nii is None else nii + (fee or 0.0) + (oi or 0.0)
    else:  # all income after interest: fair-value gains and sales are income too
        income = None if rev.value is None or fin_cost is None else rev.value + (oi or 0.0) - fin_cost
    out.append(metric(isin, "cost_to_income", _pct(safe_div(opex, income if income and income > 0 else None)), q, "TTM",
                      b, "pct", "no TTM income" if income is None else "income after interest is not positive"))
    for item, name in (("gross_npa_pct", "gnpa_pct"), ("net_npa_pct", "nnpa_pct"), ("cet1_ratio", "cet1_ratio"),
                       ("capital_adequacy_ratio", "capital_adequacy_ratio")):
        v = fd.get(item, "Q", q) or fd.get(item, "H", q) or fd.get(item, "FY", q)
        out.append(metric(isin, name, _pct(v), q, "Q", b, "pct", None if v is not None else "not in the filing"))
    if bs_end is not None:
        _returns(fd, isin, bs_end, out, with_roce=False)
        loans, how = fd.avg_bs("loans", bs_end)
        assets = fd.bs("total_assets", bs_end)
        no_lender = None
        if not bank and assets and (loans or 0.0) < MIN_LOAN_SHARE * assets:
            loans, no_lender = None, "loans are below 10% of assets (not a lender)"
        nii_b = fd.ttm("nii", bs_end).value
        out.append(metric(isin, "nim_proxy", _pct(safe_div(nii_b, loans)), bs_end, "TTM", b, "pct",
                          no_lender or (None if nii_b is not None else "no TTM net interest income"), avg=how))
        cost_item = "provisions_contingencies" if bank else "impairment_financial_instruments"
        cc = fd.ttm(cost_item, bs_end).value
        out.append(metric(isin, "credit_cost", _pct(safe_div(cc, loans)), bs_end, "TTM", b, "pct",
                          no_lender or (None if cc is not None else f"no TTM {cost_item}"), avg=how))
        if not bank:
            debt, eq = fd.bs("total_debt", bs_end), fd.bs("equity", bs_end)
            out.append(metric(isin, "debt_to_equity", safe_div(debt, eq), bs_end, "I", b, "x"))
        v, why = growth(fd.bs("loans", bs_end), fd.bs("loans", add_months(bs_end, -12)))
        out.append(metric(isin, "loan_growth_yoy", None if no_lender else v, bs_end, "I", b, "pct", no_lender or why))
    return out
