"""Map exchange XBRL concepts to the normalized line-item vocabulary of ``financial_fact``.

Indian listed companies file results XBRL with the SEBI / exchange "in-capmkt" taxonomy
(Integrated Filing - Financial, from 2025) or the older BSE "in-bse-fin" taxonomy. Both use
the same element names, so one map serves both. There are four templates:

* ``corporate``  - Ind AS Schedule III Division II (manufacturing, services, IT, ...)
* ``nbfc``       - Ind AS Division III (NBFCs, housing finance companies)
* ``bank``       - banks (RBI format, not Ind AS)
* ``insurance``  - insurers (detected only; their lines stay ``raw:`` for now)

Rules
-----
* Values are in INR (rupees), per-share values in ``INR/share``, ratios as fractions
  (``pure``: 0.0175 = 1.75 %), share counts in ``shares``.
* Signs are as filed. Expenses are positive numbers. Cash-flow purchases (capex) are
  positive numbers (outflows); the ``cash_from_*`` totals carry their sign.
* A concept that is not in the map is kept as line item ``raw:<Concept>`` with statement
  ``other``, so nothing is lost.
* Facts with a dimension (segment, detail of other expenses, ...) keep the same line item and
  put the member label in ``dimension``. ``dimension == ""`` is the whole-company value.
* When two concepts map to the same line item, the one with the lower priority number wins
  (for example EPS "continuing and discontinued" before EPS "continuing").

Normalized vocabulary
---------------------
Statement ``pl`` (profit and loss; period types Q, H, 9M, FY):
  revenue_from_operations, interest_earned, dividend_income, rental_income,
  fees_commission_income, net_gain_fair_value, sale_of_products, sale_of_services,
  other_income, total_income, cost_of_materials_consumed, purchases_stock_in_trade,
  changes_in_inventories, employee_benefit_expense, finance_costs, depreciation_amortisation,
  fees_commission_expense, net_loss_fair_value, impairment_financial_instruments,
  other_expenses, total_expenses, profit_before_exceptional_items, exceptional_items,
  profit_before_tax, current_tax, deferred_tax, total_tax, profit_continuing_operations,
  profit_discontinued_operations, share_of_associates_jv, profit_after_tax,
  profit_attributable_owners, non_controlling_interest, other_comprehensive_income,
  total_comprehensive_income, total_comprehensive_income_owners, eps_basic, eps_diluted,
  eps_basic_continuing, eps_diluted_continuing, paid_up_equity_capital, face_value_per_share,
  reserves_excluding_revaluation
  bank only: interest_on_advances, income_on_investments, interest_on_rbi_balances,
  other_interest, interest_expended, net_interest_income, operating_expenses,
  total_expenses_ex_provisions, operating_profit_before_provisions, provisions_contingencies,
  profit_ordinary_after_tax, extraordinary_items

Statement ``bs`` (balance sheet; period type I):
  property_plant_equipment, capital_work_in_progress, investment_property, goodwill,
  other_intangible_assets, intangible_assets_under_development, investments_equity_method,
  non_current_investments, non_current_loans, other_non_current_financial_assets,
  non_current_financial_assets, deferred_tax_assets, other_non_current_assets,
  non_current_assets, inventories, current_investments, trade_receivables,
  trade_receivables_non_current, cash_and_equivalents, other_bank_balances, current_loans,
  other_current_financial_assets, current_financial_assets, current_tax_assets,
  other_current_assets, current_assets, total_assets, equity_share_capital, other_equity,
  equity_attributable_owners, non_controlling_interest_bs, total_equity,
  non_current_borrowings, non_current_financial_liabilities, non_current_provisions,
  deferred_tax_liabilities, non_current_liabilities, current_borrowings, trade_payables,
  other_current_financial_liabilities, current_financial_liabilities, current_provisions,
  current_tax_liabilities, current_liabilities, total_liabilities, total_equity_and_liabilities
  NBFC: loans, investments, financial_assets, non_financial_assets, other_receivables,
  derivative_financial_assets, other_financial_assets, other_non_financial_assets,
  debt_securities, borrowings, deposits, subordinated_liabilities, other_payables,
  derivative_financial_liabilities, other_financial_liabilities, financial_liabilities,
  provisions, other_non_financial_liabilities, non_financial_liabilities
  bank: cash_and_rbi_balances, balances_with_banks, loans (= advances), investments,
  fixed_assets, other_assets, equity_share_capital (= capital), other_equity
  (= reserves and surplus), deposits, borrowings, other_liabilities_provisions

Statement ``cf`` (cash flow; period types H, FY):
  cash_generated_from_operations, income_taxes_paid, cash_from_operations,
  purchase_of_ppe, proceeds_from_sale_of_ppe, purchase_of_intangibles,
  purchase_of_intangibles_under_development, purchase_of_investment_property,
  cash_from_investing, proceeds_from_issuing_shares, proceeds_from_borrowings,
  repayments_of_borrowings, proceeds_from_debentures, dividends_paid, interest_paid,
  interest_paid_operating, lease_payments, cash_from_financing, net_change_in_cash,
  cash_and_equivalents_cf, depreciation_cf, adjustments_finance_costs

Statement ``segment`` (dimension = segment name, "" = total):
  segment_revenue, inter_segment_revenue, segment_revenue_from_operations, segment_result,
  segment_finance_costs, unallocable_expense_net, segment_profit_before_tax,
  segment_assets, unallocable_assets, net_segment_assets, segment_liabilities,
  unallocable_liabilities, net_segment_liabilities

Statement ``other`` (ratios and asset quality reported by the company):
  debt_equity_ratio_reported, interest_service_coverage_ratio_reported,
  debt_service_coverage_ratio_reported, gross_npa, net_npa, gross_npa_pct, net_npa_pct,
  capital_adequacy_ratio, cet1_ratio, at1_ratio, return_on_assets_reported,
  govt_shareholding_pct, raw:<Concept>
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from stockintel.core.contracts import AccountingTemplate, Statement


@dataclass(frozen=True)
class LineItem:
    statement: str
    line_item: str
    priority: int = 0  # lower wins when two concepts give the same line item


def _li(statement: Statement, line_item: str, priority: int = 0) -> LineItem:
    return LineItem(str(statement.value), line_item, priority)


PL, BS, CF, SEG, OTH = Statement.PL, Statement.BS, Statement.CF, Statement.SEGMENT, Statement.OTHER

# --------------------------------------------------------------------------- shared map

CONCEPT_MAP: dict[str, LineItem] = {
    # ---- P&L, Division II / III
    "RevenueFromOperations": _li(PL, "revenue_from_operations"),
    "InterestEarned": _li(PL, "interest_earned"),
    "DividendIncome": _li(PL, "dividend_income"),
    "RentalIncome": _li(PL, "rental_income"),
    "FeesAndCommissionIncome": _li(PL, "fees_commission_income"),
    "NetGainOnFairValueChanges": _li(PL, "net_gain_fair_value"),
    "RevenueFromSaleOfProduct": _li(PL, "sale_of_products"),
    "RevenueFromSaleOfServices": _li(PL, "sale_of_services"),
    "OtherIncome": _li(PL, "other_income"),
    "Income": _li(PL, "total_income"),
    "CostOfMaterialsConsumed": _li(PL, "cost_of_materials_consumed"),
    "PurchasesOfStockInTrade": _li(PL, "purchases_stock_in_trade"),
    "ChangesInInventoriesOfFinishedGoodsWorkInProgressAndStockInTrade": _li(PL, "changes_in_inventories"),
    "EmployeeBenefitExpense": _li(PL, "employee_benefit_expense"),
    "FinanceCosts": _li(PL, "finance_costs"),
    "DepreciationDepletionAndAmortisationExpense": _li(PL, "depreciation_amortisation"),
    "FeesAndCommissionExpense": _li(PL, "fees_commission_expense"),
    "NetLossOnFairValueChanges": _li(PL, "net_loss_fair_value"),
    "ImpairmentOnFinancialInstruments": _li(PL, "impairment_financial_instruments"),
    "OtherExpenses": _li(PL, "other_expenses"),
    "Expenses": _li(PL, "total_expenses"),
    "ProfitBeforeExceptionalItemsAndTax": _li(PL, "profit_before_exceptional_items"),
    "ExceptionalItemsBeforeTax": _li(PL, "exceptional_items"),
    "ProfitBeforeTax": _li(PL, "profit_before_tax"),
    "CurrentTax": _li(PL, "current_tax"),
    "DeferredTax": _li(PL, "deferred_tax"),
    "TaxExpense": _li(PL, "total_tax"),
    "ProfitLossForPeriodFromContinuingOperations": _li(PL, "profit_continuing_operations"),
    "ProfitLossFromDiscontinuedOperationsAfterTax": _li(PL, "profit_discontinued_operations"),
    "ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod": _li(PL, "share_of_associates_jv"),
    "ProfitLossForPeriod": _li(PL, "profit_after_tax"),
    "ProfitOrLossAttributableToOwnersOfParent": _li(PL, "profit_attributable_owners"),
    "ProfitOrLossAttributableToNonControllingInterests": _li(PL, "non_controlling_interest"),
    "OtherComprehensiveIncomeNetOfTaxes": _li(PL, "other_comprehensive_income"),
    "OtherComprehensiveIncome": _li(PL, "other_comprehensive_income", 1),
    "ComprehensiveIncomeForThePeriod": _li(PL, "total_comprehensive_income"),
    "ComprehensiveIncomeForThePeriodAttributableToOwnersOfParent": _li(PL, "total_comprehensive_income_owners"),
    "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations": _li(PL, "eps_basic"),
    "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations": _li(PL, "eps_diluted"),
    "BasicEarningsLossPerShareFromContinuingOperations": _li(PL, "eps_basic_continuing"),
    "DilutedEarningsLossPerShareFromContinuingOperations": _li(PL, "eps_diluted_continuing"),
    "PaidUpValueOfEquityShareCapital": _li(PL, "paid_up_equity_capital"),
    "FaceValueOfEquityShareCapital": _li(PL, "face_value_per_share"),
    "ReserveExcludingRevaluationReserves": _li(PL, "reserves_excluding_revaluation"),
    # ---- P&L, banks
    "InterestOrDiscountOnAdvancesOrBills": _li(PL, "interest_on_advances"),
    "RevenueOnInvestments": _li(PL, "income_on_investments"),
    "InterestOnBalancesWithReserveBankOfIndiaAndOtherInterBankFunds": _li(PL, "interest_on_rbi_balances"),
    "OtherInterest": _li(PL, "other_interest"),
    "InterestExpended": _li(PL, "interest_expended"),
    "NetInterestIncome": _li(PL, "net_interest_income"),
    "EmployeesCost": _li(PL, "employee_benefit_expense"),
    "OtherOperatingExpenses": _li(PL, "other_expenses"),
    "OperatingExpenses": _li(PL, "operating_expenses"),
    "ExpenditureExcludingProvisionsAndContingencies": _li(PL, "total_expenses_ex_provisions"),
    "OperatingProfitBeforeProvisionAndContingencies": _li(PL, "operating_profit_before_provisions"),
    "ProvisionsOtherThanTaxAndContingencies": _li(PL, "provisions_contingencies"),
    "ExceptionalItems": _li(PL, "exceptional_items", 1),
    "ProfitLossFromOrdinaryActivitiesBeforeTax": _li(PL, "profit_before_tax", 1),
    "ProfitLossFromOrdinaryActivitiesAfterTax": _li(PL, "profit_ordinary_after_tax"),
    "ExtraordinaryItems": _li(PL, "extraordinary_items"),
    "ProfitLossForThePeriod": _li(PL, "profit_after_tax", 1),
    "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates": _li(PL, "profit_attributable_owners", 1),
    "BasicEarningsPerShareAfterExtraordinaryItems": _li(PL, "eps_basic", 1),
    "DilutedEarningsPerShareAfterExtraordinaryItems": _li(PL, "eps_diluted", 1),
    "BasicEarningsPerShareBeforeExtraordinaryItems": _li(PL, "eps_basic", 2),
    "DilutedEarningsPerShareBeforeExtraordinaryItems": _li(PL, "eps_diluted", 2),
    # ---- balance sheet, Division II
    "PropertyPlantAndEquipment": _li(BS, "property_plant_equipment"),
    "CapitalWorkInProgress": _li(BS, "capital_work_in_progress"),
    "InvestmentProperty": _li(BS, "investment_property"),
    "Goodwill": _li(BS, "goodwill"),
    "OtherIntangibleAssets": _li(BS, "other_intangible_assets"),
    "IntangibleAssetsUnderDevelopment": _li(BS, "intangible_assets_under_development"),
    "InvestmentsAccountedForUsingEquityMethod": _li(BS, "investments_equity_method"),
    "NoncurrentInvestments": _li(BS, "non_current_investments"),
    "LoansNoncurrent": _li(BS, "non_current_loans"),
    "OtherNoncurrentFinancialAssets": _li(BS, "other_non_current_financial_assets"),
    "NoncurrentFinancialAssets": _li(BS, "non_current_financial_assets"),
    "DeferredTaxAssetsNet": _li(BS, "deferred_tax_assets"),
    "OtherNoncurrentAssets": _li(BS, "other_non_current_assets"),
    "NoncurrentAssets": _li(BS, "non_current_assets"),
    "Inventories": _li(BS, "inventories"),
    "CurrentInvestments": _li(BS, "current_investments"),
    "TradeReceivablesCurrent": _li(BS, "trade_receivables"),
    "TradeReceivables": _li(BS, "trade_receivables", 1),
    "TradeReceivablesNoncurrent": _li(BS, "trade_receivables_non_current"),
    "CashAndCashEquivalents": _li(BS, "cash_and_equivalents"),
    "BankBalanceOtherThanCashAndCashEquivalents": _li(BS, "other_bank_balances"),
    "LoansCurrent": _li(BS, "current_loans"),
    "OtherCurrentFinancialAssets": _li(BS, "other_current_financial_assets"),
    "CurrentFinancialAssets": _li(BS, "current_financial_assets"),
    "CurrentTaxAssetsNet": _li(BS, "current_tax_assets"),
    "OtherCurrentAssets": _li(BS, "other_current_assets"),
    "CurrentAssets": _li(BS, "current_assets"),
    "Assets": _li(BS, "total_assets"),
    "EquityShareCapital": _li(BS, "equity_share_capital"),
    "OtherEquity": _li(BS, "other_equity"),
    "EquityAttributableToOwnersOfParent": _li(BS, "equity_attributable_owners"),
    "NonControllingInterest": _li(BS, "non_controlling_interest_bs"),
    "Equity": _li(BS, "total_equity"),
    "BorrowingsNoncurrent": _li(BS, "non_current_borrowings"),
    "NoncurrentFinancialLiabilities": _li(BS, "non_current_financial_liabilities"),
    "ProvisionsNoncurrent": _li(BS, "non_current_provisions"),
    "DeferredTaxLiabilitiesNet": _li(BS, "deferred_tax_liabilities"),
    "NoncurrentLiabilities": _li(BS, "non_current_liabilities"),
    "BorrowingsCurrent": _li(BS, "current_borrowings"),
    "TradePayablesCurrent": _li(BS, "trade_payables"),
    "OtherCurrentFinancialLiabilities": _li(BS, "other_current_financial_liabilities"),
    "CurrentFinancialLiabilities": _li(BS, "current_financial_liabilities"),
    "ProvisionsCurrent": _li(BS, "current_provisions"),
    "CurrentTaxLiabilities": _li(BS, "current_tax_liabilities"),
    "CurrentLiabilities": _li(BS, "current_liabilities"),
    "Liabilities": _li(BS, "total_liabilities"),
    "EquityAndLiabilities": _li(BS, "total_equity_and_liabilities"),
    # ---- balance sheet, Division III (NBFC)
    "Loans": _li(BS, "loans"),
    "Investments": _li(BS, "investments"),
    "FinanicalAssets": _li(BS, "financial_assets"),  # sic, as in the taxonomy
    "FinancialAssets": _li(BS, "financial_assets", 1),
    "NonFinancialAssets": _li(BS, "non_financial_assets"),
    "OtherReceivables": _li(BS, "other_receivables"),
    "DerivativeFinancialInstrumentsFinancialAssets": _li(BS, "derivative_financial_assets"),
    "OtherFinancialAssets": _li(BS, "other_financial_assets"),
    "OtherNonFinancialAssets": _li(BS, "other_non_financial_assets"),
    "DebtSecurities": _li(BS, "debt_securities"),
    "Borrowings": _li(BS, "borrowings"),
    "Deposits": _li(BS, "deposits"),
    "SubordinatedLiabilities": _li(BS, "subordinated_liabilities"),
    "Payables": _li(BS, "trade_payables", 1),
    "DerivativeFinancialInstrumentsFinancialLiabilities": _li(BS, "derivative_financial_liabilities"),
    "OtherFinancialLiabilities": _li(BS, "other_financial_liabilities"),
    "FinancialLiabilities": _li(BS, "financial_liabilities"),
    "Provisions": _li(BS, "provisions"),
    "OtherNonFinancialLiabilities": _li(BS, "other_non_financial_liabilities"),
    "NonFinancialLiabilities": _li(BS, "non_financial_liabilities"),
    # ---- balance sheet, banks
    "CashAndBalancesWithReserveBankOfIndia": _li(BS, "cash_and_rbi_balances"),
    "BalancesWithBanksAndMoneyAtCallAndShortNotice": _li(BS, "balances_with_banks"),
    "Advances": _li(BS, "loans", 1),
    "FixedAssets": _li(BS, "fixed_assets"),
    "OtherAssets": _li(BS, "other_assets"),
    "Capital": _li(BS, "equity_share_capital", 1),
    "ReservesAndSurplus": _li(BS, "other_equity", 1),
    "OtherLiabilitiesAndProvisions": _li(BS, "other_liabilities_provisions"),
    "CapitalAndLiabilities": _li(BS, "total_equity_and_liabilities", 1),
    # ---- cash flow
    "CashFlowsFromUsedInOperations": _li(CF, "cash_generated_from_operations"),
    "IncomeTaxesPaidRefundClassifiedAsOperatingActivities": _li(CF, "income_taxes_paid"),
    "CashFlowsFromUsedInOperatingActivities": _li(CF, "cash_from_operations"),
    "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": _li(CF, "purchase_of_ppe"),
    "ProceedsFromSalesOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": _li(CF, "proceeds_from_sale_of_ppe"),
    "PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities": _li(CF, "purchase_of_intangibles"),
    "PurchaseOfIntangibleAssetsUnderDevelopment": _li(CF, "purchase_of_intangibles_under_development"),
    "PurchaseOfInvestmentPropertyClassifiedAsInvestingActivities": _li(CF, "purchase_of_investment_property"),
    "CashFlowsFromUsedInInvestingActivities": _li(CF, "cash_from_investing"),
    "ProceedsFromIssuingSharesClassifiedAsFinancingActivities": _li(CF, "proceeds_from_issuing_shares"),
    "ProceedsFromBorrowingsClassifiedAsFinancingActivities": _li(CF, "proceeds_from_borrowings"),
    "RepaymentsOfBorrowingsClassifiedAsFinancingActivities": _li(CF, "repayments_of_borrowings"),
    "ProceedsFromIssuingDebenturesNotesBondsEtc": _li(CF, "proceeds_from_debentures"),
    "DividendsPaidClassifiedAsFinancingActivities": _li(CF, "dividends_paid"),
    "InterestPaidClassifiedAsFinancingActivities": _li(CF, "interest_paid"),
    "InterestPaidClassifiedAsOperatingActivities": _li(CF, "interest_paid_operating"),
    "PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities": _li(CF, "lease_payments"),
    "CashFlowsFromUsedInFinancingActivities": _li(CF, "cash_from_financing"),
    "IncreaseDecreaseInCashAndCashEquivalents": _li(CF, "net_change_in_cash"),
    "CashAndCashEquivalentsCashFlowStatement": _li(CF, "cash_and_equivalents_cf"),
    "AdjustmentsForDepreciationAndAmortisationExpense": _li(CF, "depreciation_cf"),
    "AdjustmentsForFinanceCosts": _li(CF, "adjustments_finance_costs"),
    # ---- segments
    "SegmentRevenue": _li(SEG, "segment_revenue"),
    "InterSegmentRevenue": _li(SEG, "inter_segment_revenue"),
    "SegmentRevenueFromOperations": _li(SEG, "segment_revenue_from_operations"),
    "SegmentProfitLossBeforeTaxAndFinanceCosts": _li(SEG, "segment_result"),
    "SegmentFinanceCosts": _li(SEG, "segment_finance_costs"),
    "OtherUnallocableExpenditureNetOffUnAllocableIncome": _li(SEG, "unallocable_expense_net"),
    "SegmentProfitBeforeTax": _li(SEG, "segment_profit_before_tax"),
    "SegmentAssets": _li(SEG, "segment_assets"),
    "UnAllocableAssets": _li(SEG, "unallocable_assets"),
    "NetSegmentAssets": _li(SEG, "net_segment_assets"),
    "SegmentLiabilities": _li(SEG, "segment_liabilities"),
    "UnAllocableLiabilities": _li(SEG, "unallocable_liabilities"),
    "NetSegmentLiabilities": _li(SEG, "net_segment_liabilities"),
    # ---- reported ratios and asset quality
    "DebtEquityRatio": _li(OTH, "debt_equity_ratio_reported"),
    "InterestServiceCoverageRatio": _li(OTH, "interest_service_coverage_ratio_reported"),
    "DebtServiceCoverageRatio": _li(OTH, "debt_service_coverage_ratio_reported"),
    "GrossNonPerformingAssets": _li(OTH, "gross_npa"),
    "NonPerformingAssets": _li(OTH, "net_npa"),
    "PercentageOfGrossNpa": _li(OTH, "gross_npa_pct"),
    "PercentageOfNpa": _li(OTH, "net_npa_pct"),
    "CapitalAdequacyRatio": _li(OTH, "capital_adequacy_ratio"),
    "CET1Ratio": _li(OTH, "cet1_ratio"),
    "AdditionalTier1Ratio": _li(OTH, "at1_ratio"),
    "ReturnOnAssets": _li(OTH, "return_on_assets_reported"),
    "PercentageOfShareHeldByGovernmentOfIndia": _li(OTH, "govt_shareholding_pct"),
}

#: Template-specific overrides (concept -> line item) applied before CONCEPT_MAP.
TEMPLATE_OVERRIDES: dict[str, dict[str, LineItem]] = {
    AccountingTemplate.BANK.value: {
        # In bank results "Expenses" is not used; keep the generic map.
    },
}

RAW_PREFIX = "raw:"
_LINE_ITEM_MAX = 96


def raw_line_item(concept: str) -> str:
    """``raw:<concept>``, shortened with a hash when longer than the column (96)."""
    name = RAW_PREFIX + concept
    if len(name) <= _LINE_ITEM_MAX:
        return name
    digest = hashlib.sha1(concept.encode()).hexdigest()[:8]
    return name[: _LINE_ITEM_MAX - 9] + "~" + digest


def lookup(concept: str, template: str = AccountingTemplate.CORPORATE.value) -> LineItem:
    """Line item for a concept local name; unknown concepts give ``raw:<concept>`` / ``other``."""
    override = TEMPLATE_OVERRIDES.get(template, {}).get(concept)
    if override is not None:
        return override
    known = CONCEPT_MAP.get(concept)
    if known is not None:
        return known
    return LineItem(str(Statement.OTHER.value), raw_line_item(concept), 99)


def is_known(concept: str) -> bool:
    return concept in CONCEPT_MAP


#: All normalized line items (for documentation and tests).
VOCABULARY: frozenset[str] = frozenset(li.line_item for li in CONCEPT_MAP.values())

# --------------------------------------------------------------------------- template detection

_BANK_CONCEPTS = {"InterestExpended", "GrossNonPerformingAssets", "OperatingProfitBeforeProvisionAndContingencies",
                  "Advances", "CashAndBalancesWithReserveBankOfIndia", "ProvisionsOtherThanTaxAndContingencies"}
_INSURANCE_CONCEPTS = {"GrossPremiumIncome", "NetPremiumEarned", "PremiumEarnedNet", "NetPremiumIncome",
                       "IncomeFromPremium", "GrossPremiumWritten"}
_NBFC_CONCEPTS = {"ImpairmentOnFinancialInstruments", "FinanicalAssets", "NetGainOnFairValueChanges",
                  "FeesAndCommissionIncome", "DebtSecurities", "NetGainOnDerecognitionOfFinancialInstrumentsUnderAmortisedCostCategory"}


def detect_template(
    namespaces: list[str] | tuple[str, ...] = (),
    concepts: set[str] | frozenset[str] = frozenset(),
    *,
    comment: str | None = None,
    source_name: str | None = None,
    nonzero_concepts: set[str] | frozenset[str] | None = None,
) -> str:
    """Detect the accounting template of a results filing.

    Order: taxonomy namespace (``IntegratedFinance_Banking`` / ``_NBFC`` / ``_Insurance`` /
    ``_IndAS``), then the file comment (``IFNBFC``), then the file name (``BANKING_``,
    ``NBFC_``), then typical concepts with non-zero values.
    """
    blob = " ".join(namespaces).lower()
    if "banking" in blob:
        return AccountingTemplate.BANK.value
    if "nbfc" in blob:
        return AccountingTemplate.NBFC.value
    if "insurance" in blob:
        return AccountingTemplate.INSURANCE.value
    if "integratedfinance_indas" in blob:
        return AccountingTemplate.CORPORATE.value
    hint = f"{comment or ''} {source_name or ''}".upper()
    if "BANKING" in hint or "IFBANK" in hint:
        return AccountingTemplate.BANK.value
    if "NBFC" in hint:
        return AccountingTemplate.NBFC.value
    if "INSURANCE" in hint:
        return AccountingTemplate.INSURANCE.value
    present = set(nonzero_concepts) if nonzero_concepts is not None else set(concepts)
    if len(present & _BANK_CONCEPTS) >= 2:
        return AccountingTemplate.BANK.value
    if present & _INSURANCE_CONCEPTS:
        return AccountingTemplate.INSURANCE.value
    if "InterestEarned" in present and len(present & _NBFC_CONCEPTS) >= 1:
        return AccountingTemplate.NBFC.value
    return AccountingTemplate.CORPORATE.value
