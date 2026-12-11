from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from stockintel.analytics.order_book import (
    compute_order_book_metrics,
    is_order_driven,
    order_book_points,
    order_wins_from_announcements,
    parse_amounts,
    parse_as_of,
    parse_order_value,
    wins_by_quarter,
)
from stockintel.analytics.timeseries import FinData, facts_to_frame
from tests.business.conftest import fact, fin, load_json


@pytest.mark.parametrize(
    ("text", "crore", "currency"),
    [
        ("Receipt of order worth Rs 1,234 crore from NTPC", 1234.0, "INR"),
        ("Order of INR 56.7 Cr for transformers", 56.7, "INR"),
        ("contract of USD 12 million from a European customer", 12e6 * 88.0 / 1e7, "USD"),
        ("order worth ₹450 lakh", 4.5, "INR"),
        ("Bagging of orders aggregating to Rs.329.30 Crores", 329.3, "INR"),
        ("order value of approximately Rs 2.5 billion", 250.0, "INR"),
        ("EUR 3.2 mn order", 3.2e6 * 102.0 / 1e7, "EUR"),
        ("Rs. 1,23,45,678/- (Rupees One Crore Twenty Three Lakh)", 1.2345678, "INR"),
        ("unexecuted orders of about I 1,17,800 Lakhs", 1178.0, "INR"),  # ELECON AR: the rupee glyph reads as "I"
        ("INR 1.2 lakh crore", 120000.0, "INR"),
        ("contract value 2,500 crs", 2500.0, "INR"),
    ],
)
def test_parse_amounts(text, crore, currency):
    a = parse_amounts(text)[0]
    assert a.value_cr == pytest.approx(crore)
    assert a.currency == currency


def test_parse_amounts_skips_non_amounts():
    assert parse_amounts("face value of Rs. 10/- each") == []
    assert parse_amounts("Rs 500") == []  # plain rupees need 6+ digits
    assert parse_amounts("for the quarter ended June 30, 2026") == []
    assert parse_amounts(None) == []


def test_order_value_from_real_announcement_subjects():
    rows = load_json("order_win_announcements.json")["rows"]
    afcons = [parse_order_value(r["subject"], r["body"]) for r in rows if r["symbol"] == "AFCONS"]
    assert [a.value_cr if a else None for a in afcons] == [None, 5301.0, 900.0, 1918.0, 3469.0]
    assert afcons[3].text == "₹1,918-cr"  # "&#8377;1,918-cr" in the feed


def test_order_value_skips_order_book_amount():
    a = parse_order_value("Order book stands at Rs 5,000 crore; new order of Rs 100 crore received")
    assert a.value_cr == 100.0


def test_parse_as_of():
    assert parse_as_of("as on March 31, 2026") == date(2026, 3, 31)
    assert parse_as_of("30th September 2025") == date(2025, 9, 30)
    assert parse_as_of("Q2 FY26") == date(2025, 9, 30)
    assert parse_as_of("H1FY26") == date(2025, 9, 30)
    assert parse_as_of("FY25") == date(2025, 3, 31)
    assert parse_as_of(None, date(2024, 1, 1)) == date(2024, 1, 1)


def test_is_order_driven():
    assert is_order_driven(["Industrials", "Construction", "Construction", "Civil Construction"])[0]
    assert is_order_driven([None, "Capital Goods", None, "Heavy Electrical Equipment"])[0]
    assert not is_order_driven(["Financial Services", None, "Finance", "Housing Finance Company"], order_win_count=1)[0]
    assert not is_order_driven([None, "Capital Goods", None, "Cables - Electricals"], order_win_count=1)[0]
    assert is_order_driven([None, "Capital Goods", None, "Cables - Electricals"], order_win_count=2)[0]
    assert is_order_driven([None, "Chemicals", None, "Specialty Chemicals"], order_book_disclosed=True)[0]


def test_wins_by_quarter_from_real_rows():
    rows = [r | {"announced_at": datetime.fromisoformat(r["announced_at"])} for r in
            load_json("order_win_announcements.json")["rows"] if r["symbol"] == "AFCONS"]
    wins = order_wins_from_announcements(rows)
    q = wins_by_quarter(wins)
    assert {k.isoformat(): (v.count, v.value_cr, v.unparsed) for k, v in q.items()} == {
        "2026-06-30": (2, 5301.0, 1), "2026-09-30": (2, 2818.0, 0), "2026-12-31": (1, 3469.0, 0)}


def test_untagged_rows_are_classified_again():
    rows = [{"subject": "XYZ Ltd has bagged an order worth Rs 120 crore from BHEL", "category": "", "body": "",
             "announced_at": datetime(2026, 5, 2, tzinfo=UTC), "classified_tags": []},
            {"subject": "Board meeting intimation", "announced_at": datetime(2026, 5, 3, tzinfo=UTC)}]
    wins = order_wins_from_announcements(rows)
    assert len(wins) == 1 and wins[0].amount.value_cr == 120.0


def _elecon_like_findata() -> FinData:
    # four quarters of revenue = 2,400 crore (TTM at 2026-03-31)
    items = {("revenue_from_operations", "Q", d): v * 1e7 for d, v in
             [(date(2025, 6, 30), 500.0), (date(2025, 9, 30), 600.0), (date(2025, 12, 31), 550.0),
              (date(2026, 3, 31), 750.0), (date(2025, 3, 31), 700.0), (date(2024, 12, 31), 520.0),
              (date(2024, 9, 30), 530.0), (date(2024, 6, 30), 450.0)]}
    return FinData(facts_to_frame(fin(items)))


def test_order_book_to_revenue_hand_calculated():
    fd = _elecon_like_findata()
    facts = [
        fact("order_book", "order_book", {"value_text": "I 1,17,800 Lakhs", "as_of_text": "as on March 31, 2026"},
             date(2026, 3, 31), page=28),
        fact("order_book", "order_book", {"value_text": "Rs 950 crore", "as_of_text": "31st March 2025"}, page=5),
        fact("order_book", "order_inflow", {"value_text": "Rs 1,500 crore", "period_text": "FY26"}),
    ]
    recs, summary = compute_order_book_metrics("INE0BUSN0001", fd=fd, facts=facts,
                                               industry_cols=[None, None, None, "Heavy Electrical Equipment"])
    by = {(r.metric, r.period_end): r for r in recs}
    ratio = by[("order_book_to_revenue", date(2026, 3, 31))]
    assert ratio.value == pytest.approx(1178.0 / 2400.0)  # 0.490833 years
    assert ratio.meta["revenue_ttm_cr"] == pytest.approx(2400.0)
    growth = by[("order_book_growth_yoy", date(2026, 3, 31))]
    assert growth.value == pytest.approx((1178.0 - 950.0) / 950.0 * 100.0)
    assert summary["inflows"][0]["value_cr"] == 1500.0
    assert summary["years_of_visibility"] == pytest.approx(0.49)


def test_order_book_not_disclosed_and_wins_ttm():
    fd = _elecon_like_findata()
    anns = [{"subject": "Bagging of order worth Rs 240 crore", "classified_tags": ["order_win"],
             "announced_at": datetime(2026, 2, 10, tzinfo=UTC)},
            {"subject": "Receipt of order of Rs 120 crore", "classified_tags": ["order_win"],
             "announced_at": datetime(2025, 8, 1, tzinfo=UTC)},
            {"subject": "Bagging/Receiving of orders/contracts", "classified_tags": ["order_win"],
             "announced_at": datetime(2025, 8, 5, tzinfo=UTC)}]
    recs, summary = compute_order_book_metrics("INE0BUSN0001", fd=fd, announcements=anns,
                                               industry_cols=[None, None, None, "Civil Construction"],
                                               today=date(2026, 3, 31))
    by = {r.metric: r for r in recs if r.metric != "order_wins_q_cr"}
    assert by["order_book_to_revenue"].value is None
    assert by["order_book_to_revenue"].meta["reason"] == "order book not disclosed"
    assert by["order_wins_4q_cr"].value == 360.0
    assert by["order_wins_4q_cr"].meta["unparsed"] == 1
    assert by["order_wins_to_revenue"].value == pytest.approx(360.0 / 2400.0)


def test_not_order_driven_gives_no_metrics():
    recs, summary = compute_order_book_metrics("INE0BUSN0001", fd=None,
                                               industry_cols=[None, "Chemicals", None, "Specialty Chemicals"])
    assert recs == [] and summary["order_driven"] is False


def test_order_book_points_keep_total():
    facts = [fact("order_book", "order_book", {"value_text": "Rs 781 crore", "as_of_text": "FY26"}),
             fact("order_book", "order_book", {"value_text": "Rs 1,178 crore", "as_of_text": "FY26"})]
    pts = order_book_points(facts)
    assert len(pts) == 1 and pts[0].value_cr == 1178.0


def test_wins_without_values_give_none():
    anns = [{"subject": "Bagging/Receiving of orders/contracts", "classified_tags": ["order_win"],
             "announced_at": datetime(2026, 2, 10, tzinfo=UTC)}]
    recs, _ = compute_order_book_metrics("INE0BUSN0001", fd=None, announcements=anns,
                                         industry_cols=[None, None, None, "Civil Construction"], today=date(2026, 3, 31))
    by = {r.metric: r for r in recs}
    assert by["order_wins_4q_cr"].value is None and by["order_wins_4q_cr"].meta["reason"] == "order values not stated"
    assert by["order_wins_q_cr"].value is None
