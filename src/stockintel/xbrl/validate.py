"""Accounting identity checks on parsed results.

The checks run per period and basis on the whole-company values (``dimension == ""``):

Corporate / NBFC (Ind AS)
* ``total_income = revenue_from_operations + other_income``
* ``profit_before_exceptional_items = total_income - total_expenses``
* ``profit_before_tax = profit_before_exceptional_items + exceptional_items`` (either sign is
  accepted, because some companies file exceptional items as a positive expense)
* ``total_tax = current_tax + deferred_tax``
* ``profit_after_tax = profit_before_tax - total_tax + profit_discontinued_operations``
  (+ ``share_of_associates_jv`` when it is added after tax)
* ``total_assets = total_equity_and_liabilities = total_equity + total_liabilities``
* ``net_change_in_cash = cash_from_operations + cash_from_investing + cash_from_financing``

Banks
* ``total_income = interest_earned + other_income``
* ``total_expenses_ex_provisions = interest_expended + operating_expenses``
* ``operating_profit_before_provisions = total_income - total_expenses_ex_provisions``
* ``profit_before_tax = operating_profit_before_provisions - provisions_contingencies (+/- exceptional_items)``
* ``profit_ordinary_after_tax = profit_before_tax - total_tax``
* ``total_assets = total_equity_and_liabilities``

A check is skipped when one of its inputs is missing. Tolerance: 0.1 % of the larger value
or INR 10 lakh, whichever is larger (filers round each line separately).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from stockintel.core.contracts import AccountingTemplate, FinancialFactRecord

ABS_TOL = Decimal(1_000_000)
REL_TOL = Decimal("0.001")


@dataclass(frozen=True)
class ValidationIssue:
    check: str
    period_end: date
    period_type: str
    basis: str
    reported: Decimal
    expected: Decimal
    message: str


def _close(a: Decimal, b: Decimal, rel_tol: Decimal = REL_TOL, abs_tol: Decimal = ABS_TOL) -> bool:
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


def _check(
    issues: list[ValidationIssue],
    name: str,
    key: tuple[date, str, str],
    values: dict[str, Decimal],
    target: str,
    options: Sequence[Sequence[tuple[int, str]]],
) -> None:
    """``target`` must equal one of the signed sums in ``options`` (each a list of (sign, item))."""
    if target not in values:
        return
    reported = values[target]
    expected_values = []
    for option in options:
        if any(item not in values for _, item in option if not item.startswith("?")):
            continue
        total = Decimal(0)
        for sign, item in option:
            total += sign * values.get(item.lstrip("?"), Decimal(0))
        expected_values.append(total)
        if _close(reported, total):
            return
    if not expected_values:
        return
    expected = expected_values[0]
    issues.append(
        ValidationIssue(
            check=name,
            period_end=key[0],
            period_type=key[1],
            basis=key[2],
            reported=reported,
            expected=expected,
            message=(
                f"Check {name} failed for {key[1]} {key[0]} ({key[2]}): "
                f"{target} = {reported}, expected {expected}"
            ),
        )
    )


def validate_period(
    values: dict[str, Decimal], key: tuple[date, str, str], template: str = AccountingTemplate.CORPORATE.value
) -> list[ValidationIssue]:
    """Run the checks on one period: ``values`` maps line item -> value."""
    issues: list[ValidationIssue] = []
    if template == AccountingTemplate.BANK.value:
        _check(issues, "total_income", key, values, "total_income", [[(1, "interest_earned"), (1, "other_income")]])
        _check(issues, "bank_expenses", key, values, "total_expenses_ex_provisions",
               [[(1, "interest_expended"), (1, "operating_expenses")]])
        _check(issues, "operating_profit", key, values, "operating_profit_before_provisions",
               [[(1, "total_income"), (-1, "total_expenses_ex_provisions")]])
        _check(issues, "profit_before_tax", key, values, "profit_before_tax", [
            [(1, "operating_profit_before_provisions"), (-1, "provisions_contingencies"), (1, "?exceptional_items")],
            [(1, "operating_profit_before_provisions"), (-1, "provisions_contingencies"), (-1, "?exceptional_items")],
        ])
        _check(issues, "profit_after_tax", key, values, "profit_ordinary_after_tax",
               [[(1, "profit_before_tax"), (-1, "total_tax")]])
    else:
        _check(issues, "total_income", key, values, "total_income",
               [[(1, "revenue_from_operations"), (1, "other_income")]])
        _check(issues, "profit_before_exceptional", key, values, "profit_before_exceptional_items",
               [[(1, "total_income"), (-1, "total_expenses")]])
        if "profit_before_exceptional_items" in values:
            _check(issues, "profit_before_tax", key, values, "profit_before_tax", [
                [(1, "profit_before_exceptional_items"), (1, "?exceptional_items")],
                [(1, "profit_before_exceptional_items"), (-1, "?exceptional_items")],
                [(1, "profit_before_exceptional_items"), (1, "?exceptional_items"), (1, "?share_of_associates_jv")],
            ])
        else:
            _check(issues, "profit_before_tax", key, values, "profit_before_tax", [
                [(1, "total_income"), (-1, "total_expenses"), (1, "?exceptional_items")],
                [(1, "total_income"), (-1, "total_expenses"), (-1, "?exceptional_items")],
            ])
        _check(issues, "profit_after_tax", key, values, "profit_after_tax", [
            [(1, "profit_before_tax"), (-1, "total_tax"), (1, "?profit_discontinued_operations")],
            [(1, "profit_before_tax"), (-1, "total_tax"), (1, "?profit_discontinued_operations"),
             (1, "?share_of_associates_jv")],
        ])
    _check(issues, "total_tax", key, values, "total_tax", [[(1, "current_tax"), (1, "deferred_tax")]])
    _check(issues, "balance_sheet", key, values, "total_assets", [[(1, "total_equity_and_liabilities")]])
    _check(issues, "equity_plus_liabilities", key, values, "total_equity_and_liabilities",
           [[(1, "total_equity"), (1, "total_liabilities")]])
    _check(issues, "cash_flow", key, values, "net_change_in_cash", [
        [(1, "cash_from_operations"), (1, "cash_from_investing"), (1, "cash_from_financing")],
    ])
    return issues


def validate_facts(
    facts: Iterable[FinancialFactRecord], template: str = AccountingTemplate.CORPORATE.value
) -> list[ValidationIssue]:
    """Run all checks on parsed facts (all periods and bases)."""
    grouped: dict[tuple[date, str, str], dict[str, Decimal]] = defaultdict(dict)
    for f in facts:
        if f.dimension or f.value is None or f.statement == "segment":
            continue
        grouped[(f.period_end, f.period_type, f.basis)][f.line_item] = Decimal(f.value)
    issues: list[ValidationIssue] = []
    for key in sorted(grouped):
        issues.extend(validate_period(grouped[key], key, template))
    return issues
