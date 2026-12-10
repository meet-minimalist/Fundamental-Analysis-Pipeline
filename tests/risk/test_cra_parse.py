from __future__ import annotations

import pytest

from stockintel.markets.india.cra.parse import parse_rating_actions, parse_rating_text, rating_rank

CASES = [
    # text, rating, short-term, outlook, watch, action, INC, default
    ("CRISIL A+/Stable", "CRISIL A+", None, "Stable", None, "other", False, False),
    ("[ICRA]AA-(Negative)", "ICRA AA-", None, "Negative", None, "other", False, False),
    ("CARE BBB+; Stable", "CARE BBB+", None, "Stable", None, "other", False, False),
    ("IND A/Stable", "IND A", None, "Stable", None, "other", False, False),
    ("ACUITE BBB | Reaffirmed", "ACUITE BBB", None, None, None, "reaffirmed", False, False),
    ("IVR BBB-/Stable", "IVR BBB-", None, "Stable", None, "other", False, False),
    ("BWR BB+ ISSUER NOT COOPERATING", "BWR BB+", None, None, None, "other", True, False),
    ("Issuer not cooperating, based on best-available information; Ratings revised to "
     "‘Crisil BB-/Stable/Crisil A4+ Issuer not cooperating’",
     "CRISIL BB-", "CRISIL A4+", "Stable", None, "other", True, False),
    ("IND BBB / Stable / IND A2", "IND BBB", "IND A2", "Stable", None, "other", False, False),
    ("CARE D; ISSUER NOT COOPERATING", "CARE D", None, None, None, "other", True, True),
    ("[ICRA]D; downgraded", "ICRA D", None, None, None, "downgraded", False, True),
    ("[ICRA]AA (Rating Watch with Developing Implications)", "ICRA AA", None, None, "Developing", "other", False,
     False),
    ("IND A+/RWN", "IND A+", None, None, "Negative", "other", False, False),
    ("CRISIL AA/Watch Negative", "CRISIL AA", None, None, "Negative", "other", False, False),
    ("Provisional [ICRA]A1(SO) assigned", "Provisional ICRA A1 (SO)", "Provisional ICRA A1 (SO)", None, None,
     "assigned", False, False),
    ("CARE AA (CE); Stable", "CARE AA (CE)", None, "Stable", None, "other", False, False),
    ("Ratings downgraded to CRISIL BBB/Negative from CRISIL A-/Stable", "CRISIL BBB", None, "Negative", None,
     "downgraded", False, False),
    ("Rating revised to CARE A-; Stable from CARE BBB+; Stable", "CARE A-", None, "Stable", None, "upgraded",
     False, False),
    ("Ratings upgraded to [ICRA]A+ (Stable)", "ICRA A+", None, "Stable", None, "upgraded", False, False),
    ("CRISIL A1+ reaffirmed", "CRISIL A1+", "CRISIL A1+", None, None, "reaffirmed", False, False),
    ("Acuité A- | Stable | Assigned", "ACUITE A-", None, "Stable", None, "assigned", False, False),
    ("Ratings withdrawn", None, None, None, None, "withdrawn", False, False),
    ("CARE BB; Stable; ISSUER NOT COOPERATING; Rating moved to ISSUER NOT COOPERATING category", "CARE BB", None,
     "Stable", None, "other", True, False),
    ("Continues to remain under issuer non-cooperating category", None, None, None, None, "other", True, False),
    ("Rating suspended", None, None, None, None, "suspended", False, False),
]


@pytest.mark.parametrize("text,rating,short,outlook,watch,action,inc,default", CASES)
def test_parse_rating_text(text, rating, short, outlook, watch, action, inc, default):
    r = parse_rating_text(text)
    assert r.rating == rating
    assert r.short_term == short
    assert r.outlook == outlook
    assert r.watch == watch
    assert r.action == action
    assert r.issuer_not_cooperating is inc
    assert r.is_default is default


def test_agency_display_name_and_scale():
    r = parse_rating_text("IVR BBB-/Stable")
    assert (r.agency, r.grade, r.scale) == ("Infomerics", "BBB-", "long")
    assert parse_rating_text("[ICRA]A2+").scale == "short"


def test_no_false_symbols_in_plain_text():
    for text in ["IND AS 108 segment information", "CARE Ratings Limited", "A CRISIL report on India", "ICRA Limited"]:
        assert parse_rating_text(text).rating is None, text


def test_rank_order():
    assert rating_rank("AAA") < rating_rank("A+") < rating_rank("BBB-") < rating_rank("D")
    assert rating_rank("A1+") < rating_rank("A4")
    assert rating_rank("XYZ") is None


def test_parse_rating_actions_multi_line():
    text = "Long Term Rating CRISIL BB-/Stable\nShort Term Rating CRISIL A4+"
    out = parse_rating_actions(text)
    assert [p.rating for p in out] == ["CRISIL BB-", "CRISIL A4+"]
