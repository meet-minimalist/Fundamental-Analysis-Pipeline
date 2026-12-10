from __future__ import annotations

import pytest

from stockintel.markets.india.entity_match import (
    CompanyRef,
    EntityMatcher,
    is_private_company,
    normalize_company_name,
    normalize_person_name,
)

COMPANIES = [
    CompanyRef(1, "INE524A01029", "Gabriel India Ltd.", {"GABRIEL", "505714"}, cin="L34101PN1961PLC015735"),
    CompanyRef(2, "INE042A01014", "E.I.D. Parry (India) Ltd.", {"EIDPARRY"}),
    CompanyRef(3, "INE331A01037", "The Ramco Cements Ltd.", {"RAMCOCEM"}),
    CompanyRef(4, "INE103A01014", "Mangalore Refinery & Petrochemicals Ltd.", {"MRPL"}),
    CompanyRef(5, "INE477A01020", "Can Fin Homes Ltd.", {"CANFINHOME"}),
    CompanyRef(6, "INE248A01017", "ITI Ltd.", {"ITI"}),
    CompanyRef(7, "INE205B01031", "Elecon Engineering Co. Ltd.", {"ELECON"}),
    CompanyRef(8, "INE227W01023", "Clean Science and Technology Ltd.", {"CLEAN"}),
    CompanyRef(9, "INE509F01029", "Cupid Ltd.", {"CUPID"}),
    CompanyRef(10, "INE00LO01017", "Craftsman Automation Ltd.", {"CRAFTSMAN"}),
    CompanyRef(11, "INE522F01014", "Coal India Ltd.", {"COALINDIA"}),
    CompanyRef(12, "INE01EA01019", "Sammaan Capital Ltd.", {"SAMMAANCAP"}, aliases=["Indiabulls Housing Finance Ltd."]),
]


@pytest.fixture(scope="module")
def matcher():
    return EntityMatcher(COMPANIES)


def test_normalize():
    assert normalize_company_name("M/s. E.I.D. Parry (India) Ltd.") == "eid parry india"
    assert normalize_company_name("EID PARRY (INDIA) LIMITED") == "eid parry india"
    assert normalize_company_name("The Ramco Cements Limited") == "ramco cements"
    assert normalize_company_name("Mangalore Refinery and Petrochemicals Limited") == \
        normalize_company_name("Mangalore Refinery & Petrochemicals Ltd.")
    assert normalize_company_name("Elecon Engineering Company Limited") == "elecon engineering"
    assert normalize_person_name("Mr. A. K. Sharma") == "ak sharma"
    assert is_private_company("Gabriel Ventures India Private Limited")
    assert is_private_company("Inalfa Gabriel Sunroof Systems Pvt. Ltd.")
    assert not is_private_company("Gabriel India Limited")


@pytest.mark.parametrize("entity,isin,status", [
    ("Gabriel India Limited", "INE524A01029", "needs_review"),
    ("GABRIEL INDIA LTD", "INE524A01029", "needs_review"),
    ("EID Parry (India) Limited", "INE042A01014", "needs_review"),
    ("Ramco Cements Limited", "INE331A01037", "needs_review"),
    ("Mangalore Refinery and Petrochemicals Limited", "INE103A01014", "needs_review"),
    ("Canfin Homes Limited", "INE477A01020", "needs_review"),
    ("Elecon Engineering Company Limited", "INE205B01031", "needs_review"),
    ("Indiabulls Housing Finance Limited", "INE01EA01019", "needs_review"),
])
def test_name_only_is_needs_review(matcher, entity, isin, status):
    r = matcher.match_entity(entity)
    assert (r.isin, r.status) == (isin, status)


@pytest.mark.parametrize("entity", [
    "Inalfa Gabriel Sunroof Systems Pvt. Ltd.",
    "Gabriel Ventures India Private Limited",
    "Montfort Educational And Charitable Trust Of The Brothers Of St. Gabriel",
    "Gabriel",
    "Gabriel Industries Limited",
    "India Limited",
    "Industries Limited",
    "ITI Asset Management Limited",
    "Cupid Trades and Finance Limited",
    "Ramco Industries Limited",
    "Ramco Systems Limited",
    "Clean Max Enviro Energy Solutions Private Limited",
    "Coal India Africana Limitada Private Limited",
    "Craftsman Marketing Private Limited",
])
def test_false_positives_rejected(matcher, entity):
    assert matcher.match_entity(entity).status == "rejected", entity


def test_second_identifier_confirms(matcher):
    assert matcher.match_entity("Gabriel India Limited", symbol="GABRIEL").status == "confirmed"
    r = matcher.match_entity("Gabriel India Limited", context="ISIN INE524A01029")
    assert r.status == "confirmed" and "isin" in r.identifiers
    r = matcher.match_entity("Gabriel India Ltd", context="CIN: L34101PN1961PLC015735")
    assert r.status == "confirmed" and r.identifiers == ["cin"]
    # an identifier of ANOTHER company does not confirm
    assert matcher.match_entity("Gabriel India Ltd", context="INE042A01014").status == "needs_review"
    # identifier alone without a name match is not enough
    assert matcher.match_entity("Inalfa Gabriel Sunroof Systems Pvt Ltd", symbol="GABRIEL").status == "rejected"


def test_find_in_text(matcher):
    hits = matcher.find_in_text("Settlement Order in the matter of Gabriel India Limited")
    assert [h.isin for h in hits] == ["INE524A01029"]
    assert matcher.find_in_text("Inalfa Gabriel Sunroof Systems Pvt. Ltd.: Ratings reaffirmed") == []
    assert matcher.find_in_text("Gabriel Ventures India Private Limited goes into liquidation") == []
    # single short word needs the legal suffix
    assert matcher.find_in_text("Cupid arrows and Valentine's day sales") == []
    assert [h.isin for h in matcher.find_in_text("Cupid Ltd shares rise 5%")] == ["INE509F01029"]
    assert matcher.find_in_text("ITI students get jobs") == []
    assert [h.isin for h in matcher.find_in_text("Craftsman Automation Q2 profit up")] == ["INE00LO01017"]
    assert [h.isin for h in matcher.find_in_text("Clean Science & Technology Q2 results")] == ["INE227W01023"]
    hits = matcher.find_in_text("Coal India Ltd (INE522F01014) declares dividend")
    assert hits[0].status == "confirmed"


def test_match_entities_dedupes(matcher):
    res = matcher.match_entities(["Gabriel India Limited", "GABRIEL INDIA LTD.", "Some Person"])
    assert len(res) == 1 and res[0].isin == "INE524A01029"
