"""Section splitter on trimmed text of three real annual reports (pilot companies, FY25/FY26).

The fixtures keep header/footer lines and heading-like lines of every page (see the
``expected`` list saved with each fixture, produced from the full text)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from stockintel.documents.sections import (
    PageMap,
    _make_pages,
    parse_toc,
    section_base,
    section_basis,
    sections_of,
    split_sections,
)

FIX = Path(__file__).parents[1] / "fixtures" / "documents"


def load(name: str) -> tuple[list[str], list[tuple[str, int, int]]]:
    with gzip.open(FIX / name, "rb") as fh:
        data = json.loads(fh.read().decode("utf-8"))
    return data["pages"], [tuple(x) for x in data["expected"]]


def ranges(recs) -> dict[str, tuple[int, int]]:
    return {r.section_type: (r.page_from, r.page_to) for r in recs}


@pytest.mark.parametrize("name", ["ar_elecon_fy26_trimmed.json.gz", "ar_gabriel_fy26_trimmed.json.gz", "ar_cupid_fy25_trimmed.json.gz"])
def test_fixture_matches_full_text_result(name):
    pages, expected = load(name)
    got = [(r.section_type, r.page_from, r.page_to) for r in split_sections(pages)]
    assert got == expected


def test_elecon_two_page_spreads_and_toc():
    pages, _ = load("ar_elecon_fy26_trimmed.json.gz")
    r = ranges(split_sections(pages))
    assert r["mdna"] == (24, 27)  # found through the TOC (printed page 42 on spread pages)
    assert r["directors_report"] == (28, 35)
    assert r["brsr"][0] == 36 and r["corporate_governance"][0] == 52
    assert r["auditor_report_standalone"] == (68, 71) and r["auditor_report_consolidated"][0] == 101
    assert r["caro_standalone"][0] == 70 and "caro_consolidated" not in r
    assert r["balance_sheet_consolidated"] == (105, 105) and r["notes_consolidated"][0] == 108
    assert r["note_segment_consolidated"] == (131, 131)
    assert r["agm_notice"][0] == 136 and r["director_profiles"] == (144, 148)
    pmap = PageMap(_make_pages(pages))
    assert pmap.slope == 2 and pmap.to_pdf(130) == 68


def test_gabriel_running_headers_reject_subheadings():
    pages, _ = load("ar_gabriel_fy26_trimmed.json.gz")
    recs = split_sections(pages)
    r = ranges(recs)
    # "Corporate Governance Report" sub-heading inside the Directors' Report (p104) is not a start
    assert [x.page_from for x in recs if x.section_type == "corporate_governance"] == [125]
    assert r["directors_report"] == (96, 125) and r["mdna"] == (76, 96)
    assert r["kam_standalone"] == (203, 204) and r["caro_standalone"][0] == 210 and r["ifc_report_standalone"][0] == 208
    assert r["note_related_party_standalone"][0] == 257 and r["note_contingent_liabilities_consolidated"][0] == 355


def test_cupid_footer_labels_and_basis():
    pages, _ = load("ar_cupid_fy25_trimmed.json.gz")
    r = ranges(split_sections(pages))
    assert r["agm_notice"] == (15, 20) and r["directors_report"] == (20, 26)
    assert r["auditor_report_standalone"][0] == 69 and r["auditor_report_consolidated"][0] == 106
    assert r["notes_standalone"] == (77, 106) and r["notes_consolidated"][0] == 112
    assert r["note_segment_standalone"][0] == 97


def test_toc_parsing_title_then_number():
    pages, _ = load("ar_gabriel_fy26_trimmed.json.gz")
    toc = parse_toc(_make_pages(pages))
    got = {(e.base, e.printed_page) for e in toc if e.base}
    assert ("mdna", 73) in got and ("directors_report", 93) in got and ("brsr", 141) in got


def test_type_helpers_and_empty():
    assert section_base("kam_consolidated") == "kam" and section_basis("kam_consolidated") == "consolidated"
    assert section_base("mdna") == "mdna" and section_basis("mdna") is None
    assert split_sections([]) == []
    recs = split_sections(load("ar_elecon_fy26_trimmed.json.gz")[0])
    assert {r.section_type for r in sections_of(recs, "kam")} == {"kam_standalone", "kam_consolidated"}
    assert all(0 < r.confidence <= 1 and r.page_from <= r.page_to for r in recs)


def test_synthetic_small_report():
    pages = [
        "Contents\nBoard's Report 2\nIndependent Auditor's Report 4",
        "BOARD'S REPORT\nDear Members, your Directors present the report.",
        "Board's Report (Contd.)\nDividend details.",
        "INDEPENDENT AUDITOR'S REPORT\nTo the Members of X Limited\nReport on the Audit of the Standalone Financial Statements\nOpinion\nWe have audited",
        "Key Audit Matters\nRevenue recognition\nInformation Other than the Standalone Financial Statements\nThe Board is responsible",
        "Balance Sheet as at March 31, 2026\nEquity and liabilities\nTotal assets 100",
    ]
    r = ranges(split_sections(pages))
    assert r["directors_report"] == (2, 3)
    assert r["auditor_report_standalone"] == (4, 5)
    assert r["kam_standalone"] == (5, 5)
    assert r["balance_sheet_standalone"] == (6, 6)


# ------------------------------------------------------------------ synthetic pages (errors found in 20 reports)

OPINION = "Opinion\nWe have audited the accompanying {b} financial statements. In our opinion they are true."
FILL = "\n".join(f"line {i} of the page" for i in range(12))


def _statements(b: str) -> list[str]:
    return [
        f"{b} Balance Sheet as at March 31, 2026\n{FILL}\nTotal assets\nEquity and liabilities",
        f"{b} Statement of Profit and Loss\n{FILL}\nRevenue from operations\nProfit for the year",
        f"{b} Statement of Cash Flows\n{FILL}\nOperating activities\nInvesting activities",
    ]


def _audit(b: str) -> list[str]:
    return [
        f"Independent Auditor's Report\nReport on the Audit of the {b} Financial Statements\n" + OPINION.format(b=b.lower()),
        f"{FILL}\nThe company selects accounting policies. Accounting policies are appropriate.",
        f"{FILL}\nPartner\nMembership number",
    ]


def test_inferred_notes_do_not_cut_the_next_auditor_report():
    notes = [f"1. Corporate information\n{FILL}\nMaterial accounting policies", FILL, FILL]
    pages = [FILL, *_audit("Standalone"), *_statements("Standalone"), *notes, *_audit("Consolidated"), *_statements("Consolidated")]
    r = ranges(split_sections(pages))
    assert r["auditor_report_standalone"] == (2, 4)
    assert r["notes_standalone"] == (8, 10)
    assert r["auditor_report_consolidated"] == (11, 13)


def test_navigation_tabs_are_not_sections():
    body = [FILL] * 12 + _audit("Standalone") + _statements("Standalone") + [FILL] * 12
    pages = ["Board's Report\nCorporate Governance\nNotice\nannual general meeting\n" + p for p in body]
    r = ranges(split_sections(pages))
    assert r["auditor_report_standalone"] == (13, 15)
    assert not {"agm_notice", "corporate_governance"} & set(r)


def test_sentence_in_the_opinion_is_not_a_balance_sheet():
    audit = _audit("Consolidated")
    audit[0] += "\nConsolidated Balance Sheet as at March 31, 2026, the Consolidated\nStatement of Profit and Loss, total assets"
    r = ranges(split_sections([FILL, *audit, *_statements("Consolidated")]))
    assert r["auditor_report_consolidated"] == (2, 4)


def test_report_heading_that_is_broken_after_financial():
    pages = [FILL, "To\nThe Members of\nReport on the Audit of the Standalone Financial\nStatements\n" + OPINION.format(b="standalone"), FILL]
    assert ranges(split_sections(pages))["auditor_report_standalone"][0] == 2


def test_disclaimer_of_opinion_without_a_report_title():
    first = "Disclaimer of Opinion\nWe were engaged to audit the accompanying standalone financial statements.\nBasis for Disclaimer of Opinion"
    pages = [FILL, *_statements("Standalone"), f"Notes to the Standalone Financial Statements\n{FILL}", first, FILL, FILL,
             *_statements("Consolidated")]
    assert ranges(split_sections(pages))["auditor_report_standalone"] == (6, 8)
