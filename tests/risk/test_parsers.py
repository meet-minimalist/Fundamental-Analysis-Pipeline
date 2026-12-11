"""Parsers against trimmed real samples saved on 2026-12-10 (tests/fixtures/risk)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from stockintel.markets.india import amfi, exchange_actions, ibbi, sebi, surveillance
from stockintel.markets.india.cra import care, crisil, icra, indiaratings
from tests.conftest import fixture_path

TODAY = date(2026, 12, 10)


def fx(name: str) -> bytes:
    return fixture_path("risk", name).read_bytes()


def fj(name: str):
    return json.loads(fx(name).decode("utf-8"))


# --------------------------------------------------------------------------- SEBI


def test_sebi_listing_adjudication():
    recs = sebi.parse_listing_html(fx("sebi_list_adjudication.html"), sebi.CATEGORIES["adjudication"])
    assert len(recs) == 25
    r = next(r for r in recs if "Lyka Labs" in r.title)
    assert r.order_date == date(2026, 11, 30)
    assert r.action_type == "penalty"
    assert r.entities == ["Lyka Labs Limited"]
    assert r.source_ref == "sebi:106002"
    assert r.url.startswith("https://www.sebi.gov.in/enforcement/orders/")
    assert sebi.total_records(fx("sebi_list_adjudication.html")) == 12030


def test_sebi_other_lists():
    ch = sebi.parse_listing_html(fx("sebi_list_chairperson.html"), sebi.CATEGORIES["chairperson_members"])
    kinds = {r.title.split(" in the matter")[0]: r.action_type for r in ch}
    assert kinds["Exemption Order"] == "other"
    assert any(r.entities == ["Manju Shivkrishna Damani", "Brightcom Group Limited"] for r in ch)
    st = sebi.parse_listing_html(fx("sebi_list_settlement.html"), sebi.CATEGORIES["settlement"])
    assert all(r.action_type == "settlement" for r in st)
    rec = sebi.parse_listing_html(fx("sebi_list_recovery.html"), sebi.CATEGORIES["recovery"])
    assert all(r.action_type == "recovery" for r in rec)
    pdf = [r for r in rec if r.url and r.url.endswith(".pdf")]
    assert pdf and all(r.source_ref.startswith("sebi:") for r in pdf)
    page2 = sebi.parse_listing_html(fx("sebi_ajax_page2.html"), sebi.CATEGORIES["adjudication"])
    assert len(page2) == 25 and max(r.order_date for r in page2) <= date(2026, 9, 28)


def test_sebi_title_entities():
    p = sebi.parse_entities
    assert p("Settlement Order In the matter of PL Capital Markets Private Limited") == \
        ["PL Capital Markets Private Limited"]
    assert p("Adjudication order in the matter of trading activities of Jatesh Jain suspected to be front running "
             "the trades of Big Client") == ["Jatesh Jain"]
    assert p("Completion of Recovery Certificate No. 9219 of 2026 issued against Jitendra Surendra Gupta "
             "(PAN – AEJPG1171R) in the matter of Oriental Trimex Limited") == \
        ["Jitendra Surendra Gupta", "Oriental Trimex Limited"]
    assert p("Ex-Parte Interim Order in the matter of Le Lavoir Limited and Others") == ["Le Lavoir Limited"]
    assert p("Order in the matter of GB Global Limited (earlier known as Mandhana Industries Limited)") == \
        ["GB Global Limited"]


# --------------------------------------------------------------------------- surveillance


def test_surv_codes():
    assert surveillance.parse_surv_code("LTASM I & GSM 0 (50)") == [("ASM_LT", "I"), ("GSM", "0")]
    assert surveillance.parse_surv_code("IBC - Receipt & GSM 0 (62)") == [("IBC", "Receipt"), ("GSM", "0")]
    assert surveillance.parse_surv_code("GSM - VI (6)") == [("GSM", "VI")]
    assert surveillance.parse_surv_code("ESM II & GSM 0 (37)") == [("ESM", "II"), ("GSM", "0")]
    assert surveillance.parse_surv_code("LTASM - IV (16)") == [("ASM_LT", "IV")]


def test_nse_surveillance_files():
    asm = surveillance.parse_nse_asm(fj("nse_asm.json"), TODAY)
    assert {r.measure for r in asm} == {"ASM_LT", "ASM_ST"}
    aaa = [r for r in asm if r.symbol == "AAATECH"]
    assert len(aaa) == 1 and aaa[0].stage == "I" and aaa[0].as_of == TODAY  # duplicate row removed
    gsm = surveillance.parse_nse_coded(fj("nse_gsm.json"), "gsmTime", TODAY)
    assert {"GSM", "IBC", "ESM", "ASM_LT"} <= {r.measure for r in gsm}
    agstra = {(r.measure, r.stage) for r in gsm if r.symbol == "AGSTRA"}
    assert agstra == {("IBC", "Receipt"), ("GSM", "0")}
    esm = surveillance.parse_nse_coded(fj("nse_esm.json"), "esmTime", TODAY)
    assert {r.stage for r in esm if r.measure == "ESM"} == {"I", "II"}
    t2t = surveillance.parse_nse_sec_list(fx("nse_sec_list.csv").decode(), TODAY)
    assert {r.stage for r in t2t} == {"BE", "BZ"} and all(r.measure == "T2T" for r in t2t)
    assert len(t2t) == 8


# --------------------------------------------------------------------------- exchange actions


def test_nse_sop_fines():
    recs = exchange_actions.parse_nse_sop_fines(fx("nse_sop_fines.xlsx"))
    assert recs and all(r.regulator == "NSE" and r.action_type == "fine" for r in recs)
    mrpl = [r for r in recs if r.entities[1] == "MRPL"]
    assert mrpl
    first = next(r for r in mrpl if r.order_date == date(2020, 6, 30))
    assert first.amount == Decimal("455000") and "Reg. 17" in first.title and "SOP_PSU" in first.title
    assert len({r.source_ref for r in recs}) == len(recs)


def test_nse_noncompliant():
    res = exchange_actions.parse_nse_noncompliant(fx("nse_noncompliant.xlsx"), "u", TODAY)
    assert len(res.actions) == 7
    z = {r.symbol: r for r in res.z_category}
    assert z["STINDIA"].start_date == date(2020, 10, 12) and z["STINDIA"].measure == "Z"
    assert exchange_actions.find_noncompliant_link(
        'x "//nsearchives.nseindia.in//web/mediaattachment/2026-12/Noncompliant_companies__Promoter_x.xlsx" y'
    ).startswith("https://nsearchives.nseindia.in")


def test_auditor_resignation_parser():
    p = exchange_actions.parse_auditor_resignation
    bad = p("M/s ABC & Co., Statutory Auditors, have resigned as the management did not provide the information "
            "and explanations required; we were unable to obtain sufficient appropriate audit evidence.")
    assert bad.with_concerns and "insufficient_evidence" in bad.concerns
    ok = p("The Statutory Auditor resigned due to pre-occupation with other assignments. There are no other "
           "material reasons other than those provided.")
    assert ok.is_auditor_resignation and not ok.with_concerns and ok.benign_reason and ok.states_no_concern
    assert not p("Appointment of Mr. X as Independent Director").is_auditor_resignation


# --------------------------------------------------------------------------- AMFI / IBBI


def test_amfi():
    links = amfi.find_workbook_links(fx("amfi_page.html").decode())
    assert links[0] == (date(2026, 6, 30), "https://portal.amfiindia.com/spages/AverageMarketCapitalization30Jun2026.xlsx")
    rows = amfi.parse_workbook(fx("amfi_categorisation.xlsx"))
    by = {r.isin: r for r in rows}
    assert by["INE002A01018"].category == "large" and by["INE002A01018"].rank == 1
    assert by["INE524A01029"].category in {"mid", "small"}
    assert {r.category for r in rows} == {"large", "mid", "small"}
    assert by["INE002A01018"].nse_symbol == "RELIANCE"


def test_ibbi():
    recs = ibbi.parse_announcements(fx("ibbi_pa.html"))
    assert len(recs) == 20
    vol = next(r for r in recs if "ISRA VISION" in r.title)
    assert vol.action_type == "other" and vol.order_date == date(2026, 12, 9)
    cirp = next(r for r in recs if "TECH4BILLION" in r.title)
    assert cirp.action_type == "insolvency" and cirp.entities == ["TECH4BILLION MEDIA PRIVATE LIMITED"]
    assert "SAREGAMA" not in " ".join(cirp.entities)  # applicant is not an entity
    assert cirp.url.startswith("https://ibbi.gov.in/uploads/announcement/")
    g = ibbi.parse_announcements(fx("ibbi_search_gabriel.html"))
    assert len(g) == 2 and g[0].entities == ["GABRIEL VENTURES INDIA PRIVATE LIMITED"]


# --------------------------------------------------------------------------- rating agencies


def test_crisil_listing_and_rationale():
    recs = crisil.parse_listing(fj("crisil_rr.json"))
    assert len(recs) == 15
    r = recs[0]
    assert r.company_name == "JS Auto Cast Foundry India Private Limited"
    assert r.rating == "CRISIL BB-" and r.outlook == "Stable" and r.issuer_not_cooperating
    assert r.action_date == date(2026, 12, 10) and r.source_ref == "crisil:2203356"
    assert r.rationale_url.startswith(crisil.DOC_BASE)
    info = crisil.parse_rationale(fx("crisil_rationale.html"))
    assert info["amount_cr"] == Decimal("39")
    assert info["long"].rating == "CRISIL BB-" and info["short"].rating == "CRISIL A4+"
    assert crisil.name_variants("Gabriel India Ltd.")[0] == "Gabriel India Limited"


def test_icra():
    recs = icra.parse_search_page(fx("icra_search_gabriel.html"))
    names = {r.company_name for r in recs}
    assert "Inalfa Gabriel Sunroof Systems Pvt. Ltd." in names
    r = next(r for r in recs if r.source_ref == "icra:143507")
    assert r.rationale_url == "https://www.icra.in/Rating/ShowRationalReportFilePdfViewer/143507"  # the PDF, not the viewer page
    assert r.action == "reaffirmed" and r.action_date == date(2026, 6, 9)
    inc = next(r for r in recs if r.source_ref == "icra:144951")
    assert inc.issuer_not_cooperating
    parsed = icra.parse_rationale_text(fx("icra_rationale_143507.txt").decode("utf-8"))
    assert parsed.rating == "ICRA A-" and parsed.outlook == "Stable" and parsed.short_term == "ICRA A2+"
    assert icra.search_keyword("The Ramco Cements Ltd.") == "Ramco Cements"


def test_care_and_indiaratings():
    recs = care.parse_rating_list(fj("care_rating_list.json"), care.pr_url_map(fj("care_company_listing.json")))
    assert recs[0].company_name == "Jindal Saw Limited" and recs[0].rating == "CARE A1+"
    assert recs[0].rationale_url.endswith("Jindal_Saw_Limited.pdf")
    ind = indiaratings.parse_issuer_details(fj("indra_issuer_details.json"), "13038", TODAY)
    assert ind[0].rating == "IND BBB" and ind[0].outlook == "Stable" and ind[0].amount_cr == Decimal("6150")
    assert ind[0].action_date == TODAY and ind[0].agency == "India Ratings"
