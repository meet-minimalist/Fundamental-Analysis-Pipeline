from datetime import date

from stockintel.analytics.customers import compute_customer_metrics, share_pct

FY, Q = date(2026, 3, 31), date(2026, 9, 30)


def fact(key, end, page=1, **value):
    return {"module": "customers", "key": key, "period_end": end, "page": page, "value": value}


def run(facts):
    return {r.metric: r for r in compute_customer_metrics("INE000CUST01", facts, None)[0]}


def test_newer_document_without_customer_data_does_not_hide_the_value():
    r = run([fact("top_customers_share", FY, n_text="top 10", share_text="84%"),
             fact("export_share", FY, share_text="66%"), fact("geography_revenue", Q, region="India", share_text="40%")])
    assert (r["customer_concentration"].value, r["customer_concentration"].period_end) == (84, FY)
    assert r["export_share"].value == 66


def test_same_customer_in_both_statements_counts_once():
    r = run([fact("major_customer", FY, 211, share_text="10%"), fact("major_customer", FY, 273, share_text="10%")])
    assert r["customer_concentration"].value == 10
    r = run([fact("major_customer", FY, 211, share_text="12%"), fact("major_customer", FY, 211, share_text="15%")])
    assert r["customer_concentration"].value == 27


def test_consolidated_is_preferred():
    r = run([fact("top_customers_share", FY, n_text="top five", share_text="34%", basis="standalone"),
             fact("top_customers_share", FY, n_text="top five", share_text="32%", basis="consolidated")])
    assert r["customer_concentration"].value == 32


def test_amount_is_better_than_the_disclosure_limit():
    v = {"share_text": "more than 10%", "amount_text": "Rs 1,08,782.90 lakhs"}
    assert round(share_pct(v, 2023.0)[0], 1) == 53.8
    assert share_pct(v, None)[0] == 10
    assert share_pct({"share_text": "12%", "amount_text": "Rs 50 crore"}, 100.0)[0] == 12
