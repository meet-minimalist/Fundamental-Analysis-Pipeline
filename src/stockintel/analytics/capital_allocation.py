"""Capital allocation (module 13): where the cash goes, and what it earns.

Numbers come from XBRL (``FinData``), per fiscal year (cash flows are filed half-yearly; FY values are
used). Cash-flow items are taken as absolute values (filers use both signs for outflows).

Per fiscal year (period type FY):

* ``capex_to_cfo``          capex / cash from operations (None when CFO <= 0)
* ``capex_to_depreciation`` capex / depreciation and amortisation
* ``dividend_payout``       dividends paid (cash flow) / profit attributable to owners, pct
* ``rnd_to_revenue``        R&D expenditure (annual-report fact ``capex.rnd_expense``, parsed in code) /
                            revenue, pct; "not disclosed" when there is no R&D fact
* ``employee_cost_to_revenue`` employee benefit expense / revenue, pct
* ``cash_deployed_cr``      sum of uses (INR crore): capex + acquisitions + dividends + buybacks + net debt
                            repayment (repayments - new borrowings, when positive). ``meta.cash_use_mix`` =
                            share of each use in pct.

Over several years:

* ``capex_to_cfo_3y``  sum of capex / sum of CFO over the last (up to) 3 fiscal years
* ``incremental_roce`` (EBIT(t) - EBIT(t-n)) / (CE(t) - CE(t-n)), pct, n = up to 3 years
  (CE = equity + total debt at the fiscal-year end). None when capital employed did not grow.

``capex_plans_vs_commissioning`` (summary, no metric): announced capex plans (facts ``capex_plan``)
matched to commissioning facts (``commissioning``) and Reg 30 ``capacity_expansion`` announcements
by fuzzy text match; a plan whose timeline has passed without a match is "overdue".
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any

from rapidfuzz import fuzz
from rapidfuzz.utils import default_process

from stockintel.analytics.order_book import CRORE, parse_amounts, parse_as_of
from stockintel.analytics.timeseries import FinData, metric, safe_div
from stockintel.core.contracts import MetricRecord
from stockintel.core.periods import add_months

ACQUISITION_PREFIXES = ("raw:CashFlowsUsedInObtainingControlOfSubsidiaries", "raw:OtherCashPaymentsToAcquireInterestsInJointVentures")
BUYBACK_PREFIXES = ("raw:PaymentsToAcquireOrRedeemEntitysShares",)


def _abs(v: float | None) -> float | None:
    return None if v is None else abs(v)


def _raw_fy(fd: FinData, prefixes: Sequence[str], fy_end: date) -> float | None:
    """Sum of FY values of raw XBRL concepts whose line item starts with one of ``prefixes``."""
    total, found = 0.0, False
    for (item, ptype, end), v in fd._v.items():  # noqa: SLF001 - raw concepts have hashed suffixes
        if ptype == "FY" and end == fy_end and item.startswith(tuple(prefixes)):
            total += abs(v)
            found = True
    return total if found else None


def _fact_get(f: Any, k: str) -> Any:
    return f.get(k) if isinstance(f, dict) else getattr(f, k, None)


def year_uses(fd: FinData, fy_end: date) -> dict[str, float | None]:
    """Cash uses and sources of one fiscal year (INR)."""
    g = lambda item: fd.fy(item, fy_end).value  # noqa: E731
    repaid = _abs(g("repayments_of_borrowings"))
    raised = sum(abs(v) for v in (g("proceeds_from_borrowings"), g("proceeds_from_debentures")) if v is not None)
    net_repay = None if repaid is None else max(0.0, repaid - raised)
    return {
        "cfo": g("cash_from_operations"),
        "capex": _abs(g("capex")),
        "acquisitions": _raw_fy(fd, ACQUISITION_PREFIXES, fy_end),
        "dividends": _abs(g("dividends_paid")),
        "buybacks": _raw_fy(fd, BUYBACK_PREFIXES, fy_end),
        "debt_repayment_net": net_repay,
        "debt_repaid": repaid,
        "debt_raised": raised or None,
        "equity_raised": _abs(g("proceeds_from_issuing_shares")),
        "interest_paid": _abs(g("interest_paid")),
        "employee_cost": g("employee_benefit_expense"),
        "depreciation": g("depreciation_amortisation"),
        "revenue": g("revenue"),
        "pat_owners": g("pat_owners"),
        "ebit": g("ebit"),
    }


USE_KEYS = ("capex", "acquisitions", "dividends", "buybacks", "debt_repayment_net")


def cash_use_mix(uses: dict[str, float | None]) -> tuple[float | None, dict[str, float]]:
    vals = {k: uses.get(k) or 0.0 for k in USE_KEYS}
    total = sum(vals.values())
    if total <= 0:
        return None, {}
    return total, {k: round(v / total * 100.0, 2) for k, v in vals.items()}


def _ce(fd: FinData, d: date) -> float | None:
    eq = fd.bs("total_equity", d) or fd.bs("equity", d)
    return None if eq is None else eq + (fd.bs("total_debt", d) or 0.0)


def rnd_by_year(facts: Iterable[Any], fy_ends: Sequence[date]) -> dict[date, dict[str, Any]]:
    """R&D amount (INR crore) per fiscal year from ``rnd_expense`` facts; 'total' wins over parts."""
    rank = {"total": 3, "unknown": 2, "revenue": 1, "capital": 1}
    out: dict[date, dict[str, Any]] = {}
    for f in facts:
        if _fact_get(f, "key") != "rnd_expense":
            continue
        v = _fact_get(f, "value") or {}
        amts = parse_amounts(v.get("value_text"))
        if not amts:
            continue
        pe = parse_as_of(v.get("period_text"), _fact_get(f, "period_end"))
        if pe is None or pe not in fy_ends:
            continue
        kind = v.get("kind", "unknown")
        cur = out.get(pe)
        cand = {"value_cr": amts[0].value_cr, "kind": kind, "text": amts[0].text, "page": _fact_get(f, "page")}
        if cur is None or rank.get(kind, 0) > rank.get(cur["kind"], 0):
            out[pe] = cand
        elif cur["kind"] in ("revenue", "capital") and kind in ("revenue", "capital") and kind != cur["kind"]:
            out[pe] = {**cur, "value_cr": cur["value_cr"] + cand["value_cr"], "kind": "revenue+capital"}
    return out


def compute_capital_allocation(
    fd: FinData, isin: str, facts: Sequence[Any] = (), *, years: int = 5
) -> tuple[list[MetricRecord], dict[str, Any]]:
    """Metrics + summary for one company (see the module docstring)."""
    out: list[MetricRecord] = []
    summary: dict[str, Any] = {"years": []}
    if fd is None or fd.empty:
        return out, {"note": "no XBRL data"}
    b = fd.basis
    fy_ends = [e for e in fd.fy_ends("revenue")][-years:]
    rnd = rnd_by_year(facts, fy_ends)
    for e in fy_ends:
        u = year_uses(fd, e)
        cfo, capex = u["cfo"], u["capex"]
        out.append(metric(isin, "capex_to_cfo", safe_div(capex, cfo) if (cfo or 0) > 0 else None, e, "FY", b, "x",
                          "CFO is zero or negative" if cfo is not None and cfo <= 0 else None))
        out.append(metric(isin, "capex_to_depreciation", safe_div(capex, u["depreciation"]), e, "FY", b, "x"))
        payout = safe_div(u["dividends"], u["pat_owners"]) if (u["pat_owners"] or 0) > 0 else None
        out.append(metric(isin, "dividend_payout", None if payout is None else payout * 100.0, e, "FY", b, "pct",
                          "loss year" if (u["pat_owners"] or 0) <= 0 and u["pat_owners"] is not None else None,
                          source="cash flow dividends paid"))
        emp = safe_div(u["employee_cost"], u["revenue"])
        out.append(metric(isin, "employee_cost_to_revenue", None if emp is None else emp * 100.0, e, "FY", b, "pct"))
        r = rnd.get(e)
        rr = safe_div(r["value_cr"] * CRORE, u["revenue"]) if r else None
        out.append(metric(isin, "rnd_to_revenue", None if rr is None else rr * 100.0, e, "FY", b, "pct",
                          None if r else "R&D not disclosed (no validated R&D fact)",
                          **({"rnd_cr": round(r["value_cr"], 2), "rnd_kind": r["kind"], "page": r["page"]} if r else {})))
        total, mix = cash_use_mix(u)
        out.append(metric(isin, "cash_deployed_cr", None if total is None else total / CRORE, e, "FY", b, "INR crore",
                          "no cash uses reported" if total is None else None, cash_use_mix=mix or None))
        summary["years"].append({
            "fy_end": e.isoformat(),
            **{k: (round(v / CRORE, 2) if isinstance(v, float) else v) for k, v in u.items()},
            "cash_use_mix": mix,
            "cwip_change_cr": _delta_cr(fd, "capital_work_in_progress", e),
            "net_block_change_cr": _delta_cr(fd, "property_plant_equipment", e),
        })

    # multi-year
    last3 = fy_ends[-3:]
    capex_sum = [year_uses(fd, e)["capex"] for e in last3]
    cfo_sum = [year_uses(fd, e)["cfo"] for e in last3]
    if last3 and all(v is not None for v in capex_sum + cfo_sum):
        s_cfo = sum(cfo_sum)
        out.append(metric(isin, "capex_to_cfo_3y", safe_div(sum(capex_sum), s_cfo) if s_cfo > 0 else None, last3[-1],
                          "FY", b, "x", "CFO sum not positive" if s_cfo <= 0 else None, years=len(last3)))
    if fy_ends:
        end = fy_ends[-1]
        out.append(incremental_roce(fd, isin, end))
    return out, summary


def _delta_cr(fd: FinData, item: str, end: date) -> float | None:
    cur, prev = fd.bs(item, end), fd.bs(item, add_months(end, -12))
    return None if cur is None or prev is None else round((cur - prev) / CRORE, 2)


#: With a smaller change of capital the ratio has no meaning.
MIN_CE_GROWTH = 0.10


def incremental_roce(fd: FinData, isin: str, end: date, max_years: int = 3) -> MetricRecord:
    """(EBIT(end) - EBIT(start)) / (CE(end) - CE(start)) with the longest span of 1..3 years that has data."""
    ebit_end, ce_end = fd.fy("ebit", end).value, _ce(fd, end)
    for n in range(max_years, 0, -1):
        start = add_months(end, -12 * n)
        ebit_s, ce_s = fd.fy("ebit", start).value, _ce(fd, start)
        if None in (ebit_end, ce_end, ebit_s, ce_s):
            continue
        d_ce = ce_end - ce_s
        if d_ce <= 0 or d_ce < MIN_CE_GROWTH * abs(ce_s):
            return metric(isin, "incremental_roce", None, end, "FY", fd.basis, "pct",
                          "capital employed did not grow" if d_ce <= 0 else "capital employed grew less than 10%", years=n)
        return metric(isin, "incremental_roce", (ebit_end - ebit_s) / d_ce * 100.0, end, "FY", fd.basis, "pct",
                      years=n, delta_ebit_cr=round((ebit_end - ebit_s) / CRORE, 2), delta_ce_cr=round(d_ce / CRORE, 2))
    return metric(isin, "incremental_roce", None, end, "FY", fd.basis, "pct", "needs EBIT and capital employed of 2 years")


_GENERIC = {"plant", "plants", "new", "capacity", "expansion", "project", "facility", "unit", "line", "commercial",
            "production", "phase", "the", "and", "for", "with", "at", "of", "in", "company", "capex", "setting", "up"}


def match_score(plan: str, done: str) -> float:
    """0-100: fuzzy token-set ratio (case ignored), or the share of the plan's distinctive words
    (5+ letters, not generic words like 'plant') that the commissioning text contains."""
    fuzzy = fuzz.token_set_ratio(plan, done, processor=default_process)
    words = {w for w in re.findall(r"[a-z]{5,}", plan.lower()) if w not in _GENERIC}
    if not words:
        return fuzzy
    found = sum(1 for w in words if w in done.lower())
    return max(fuzzy, found / len(words) * 100.0 if found else 0.0)


def capex_plans_vs_commissioning(
    facts: Sequence[Any], announcements: Sequence[Any] = (), today: date | None = None
) -> list[dict[str, Any]]:
    """Announced capex plans and whether a matching commissioning was reported."""
    today = today or date.today()
    plans = [f for f in facts if _fact_get(f, "key") == "capex_plan"]
    done: list[tuple[str, str | None]] = []
    for f in facts:
        if _fact_get(f, "key") == "commissioning":
            v = _fact_get(f, "value") or {}
            done.append((f"{v.get('asset', '')} {v.get('capacity_text', '')}", v.get("date_text")))
    for a in announcements:
        tags = _fact_get(a, "classified_tags") or []
        if "capacity_expansion" in tags:
            at = _fact_get(a, "announced_at")
            done.append((_fact_get(a, "subject") or "", at.date().isoformat() if at else None))
    out = []
    for f in plans:
        v = _fact_get(f, "value") or {}
        text = f"{v.get('purpose', '')} {v.get('capacity_text', '')}"
        best = max(done, key=lambda d: match_score(text, d[0]), default=None)
        score = match_score(text, best[0]) if best else 0
        due = parse_as_of(v.get("timeline_text"))
        amts = parse_amounts(v.get("value_text"))
        status = "commissioned" if score >= 50 else ("overdue" if due and due < today else "pending")
        out.append({"purpose": v.get("purpose"), "value_cr": round(amts[0].value_cr, 2) if amts else None,
                    "timeline": v.get("timeline_text"), "due": due.isoformat() if due else None, "status": status,
                    "matched": best[0][:160] if best and score >= 50 else None, "page": _fact_get(f, "page")})
    return out
