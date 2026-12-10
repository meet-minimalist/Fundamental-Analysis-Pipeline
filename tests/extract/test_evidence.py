from __future__ import annotations

from stockintel.extract.evidence import normalize_text, numbers_in, validate_evidence

PAGES = [
    "Cover page\nAnnual Report 2025-26",
    "The Company recorded revenue of ₹ 1,234.56 crore during the year.\n"
    "Our manu-\nfacturing plant at Pune operated at 82% capacity utilisation.",
    "The Board recommends a dividend of “₹ 5.00” per equity share – subject to approval of the members.",
    "In our opinion and to the best of our information and according to the explanations given to us, "
    "the aforesaid standalone financial statements give a true and fair view.",
]


def test_normalise():
    assert normalize_text("Board’s  “Report” –\n2025") == "board's \"report\"-2025"
    assert normalize_text("manu-\nfacturing") == "manufacturing"
    assert numbers_in("₹ 1,23,456.70 and 82%") == ["123456.70", "82"]


def test_exact_quote_on_cited_page():
    r = validate_evidence("The Company recorded revenue of ₹ 1,234.56 crore during the year.", 2, PAGES)
    assert r.ok and r.corrected_page == 2 and r.note == "ok"


def test_hyphenation_quotes_dashes_case():
    assert validate_evidence("our manufacturing plant at Pune operated at 82% capacity", 2, PAGES).ok
    assert validate_evidence('recommends a dividend of "₹ 5.00" per equity share - subject to approval', 3, PAGES).ok


def test_page_corrected_neighbour_and_whole_document():
    r = validate_evidence("recommends a dividend of “₹ 5.00” per equity share", 2, PAGES)
    assert r.ok and r.corrected_page == 3 and r.page_changed
    r2 = validate_evidence("give a true and fair view", 1, PAGES)
    assert r2.ok and r2.corrected_page == 4
    r3 = validate_evidence("give a true and fair view", None, PAGES)
    assert r3.ok and r3.corrected_page == 4


def test_changed_number_is_rejected():
    r = validate_evidence("The Company recorded revenue of ₹ 1,234.66 crore during the year.", 2, PAGES)
    assert not r.ok and "1234.66" in r.note


def test_invented_quote_is_rejected():
    r = validate_evidence("The auditor resigned citing lack of information from management.", 2, PAGES)
    assert not r.ok and "not found" in r.note


def test_ellipsis_parts_must_match_on_one_page():
    assert validate_evidence("In our opinion and to the best of our information ... give a true and fair view", 4, PAGES).ok
    assert not validate_evidence("In our opinion and to the best ... operated at 82% capacity utilisation", 4, PAGES).ok


def test_short_and_empty():
    assert not validate_evidence("Pune", 2, PAGES).ok
    assert not validate_evidence("some long enough quote text", 1, []).ok


def test_quote_across_page_boundary():
    pages = ["first part of the sentence that goes on", "and ends on the next page here.", "x"]
    r = validate_evidence("sentence that goes on and ends on the next page", 1, pages)
    assert r.ok and r.corrected_page == 1
