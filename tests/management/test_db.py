from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from stockintel.analytics.management_service import run_management, store_module
from stockintel.core import models as m
from stockintel.core.contracts import ParsedDocument, ParsedPage
from stockintel.documents.parse import save_parsed

from .conftest import load_fixture

pytestmark = pytest.mark.db

ISIN = "INE0MGMT0001"
CR = Decimal(10_000_000)


def _company(s) -> m.Company:
    c = m.Company(isin=ISIN, name="Mgmt Test Engineering Ltd", primary_exchange="NSE", primary_symbol="MGMTTEST",
                  in_pilot=True, tier="C")
    s.add(c)
    s.flush()
    s.add(m.Listing(company_id=c.id, exchange="NSE", symbol="MGMTTEST"))
    for end, rev, exp, pat in ((date(2026, 3, 31), 1000, 880, 70), (date(2027, 3, 31), 1150, 1000, 90)):
        for item, v in (("revenue_from_operations", rev), ("total_expenses", exp), ("profit_after_tax", pat),
                        ("finance_costs", 10), ("depreciation_amortisation", 20)):
            s.add(m.FinancialFact(company_id=c.id, period_end=end, period_type="FY", basis="standalone",
                                  statement="pl", line_item=item, dimension="", value=v * CR, unit="INR"))
    s.flush()
    return c


def _doc(s, company: m.Company, pages: list[str], doc_type: str, published: datetime | None, period_end: date | None,
         sha: str) -> m.Document:
    path = save_parsed(ParsedDocument(pages=[ParsedPage(number=i + 1, text=t) for i, t in enumerate(pages)],
                                      parser="test"), company_key=ISIN, doc_type=doc_type, sha256=sha)
    d = m.Document(company_id=company.id, doc_type=doc_type, source="test", source_url=f"https://example.test/{sha}",
                   title=f"{doc_type} {sha}", published_at=published, period_end=period_end, sha256=sha,
                   text_path=str(path), parse_status="parsed", pages=len(pages))
    s.add(d)
    s.flush()
    return d


GUIDANCE = {"guidance": [
    {"metric": "revenue_growth", "target_text": "somewhere around 15%", "period_text": "H2",
     "evidence": {"quote": "we are looking for mid-double-digit revenue growth, and this can be somewhere around "
                           "15% in that range", "page": 8}},
    {"metric": "plant_commissioning", "target_text": "new plant in Sanand", "period_text": "FY29",
     "evidence": {"quote": "this is not a real sentence of the transcript about a plant", "page": 9}},
]}


def _answers(messages):
    system = messages[0]["content"]
    if "Find GUIDANCE" in system:
        return GUIDANCE
    if "evasive" in system:
        return {"evasive": []}
    if "directors" in system.lower() and "people" in system:
        return {"people": []}
    if "remuneration" in system:
        return {"items": []}
    return {"checks": []}


def test_run_management_end_to_end(db_session, fake_llm):
    s = db_session
    c = _company(s)
    fx = load_fixture("elecon_q2fy27_transcript")
    d1 = _doc(s, c, fx["page_list"], "transcript", datetime(2026, 10, 22, tzinfo=UTC), date(2026, 9, 30), "a" * 64)
    d2 = _doc(s, c, fx["page_list"][:9] + [""] * 10, "transcript", datetime(2027, 1, 20, tzinfo=UTC),
              date(2026, 12, 31), "b" * 64)  # repeats the 15 % guidance
    ar = load_fixture("cupid_ar_din_pages")
    _doc(s, c, ar["page_list"], "annual_report", datetime(2026, 8, 1, tzinfo=UTC), date(2026, 3, 31), "c" * 64)
    s.add(m.Announcement(company_id=None, exchange="NSE", exchange_ref="mgmt-1", symbol="MGMTTEST",
                         announced_at=datetime(2026, 6, 1, tzinfo=UTC), subject="Resignation of Company Secretary",
                         classified_type="reg30_event", classified_tags=["kmp_change", "cs_change"]))
    s.flush()

    llm = fake_llm(_answers)
    out = run_management(ISIN, session=s, llm=llm, as_of=date(2027, 7, 1))
    assert out["status"] == "ok" and out["llm"] is True and out["transcripts"] == 2
    assert out["guidance_new"] == 1 and out["guidance_repeated"] == 1  # invented plant quote rejected

    rows = s.scalars(select(m.Guidance).where(m.Guidance.company_id == c.id)).all()
    assert len(rows) == 1
    g = rows[0]
    assert g.made_in_document_id == d1.id and g.due_period_end == date(2027, 3, 31)
    assert g.status == "met" and g.resolution["actual"] == pytest.approx(15.0)
    assert [r["document_id"] for r in g.resolution["repeated_in"]] == [d2.id]

    tone = s.scalars(select(m.ExtractedFact).where(m.ExtractedFact.company_id == c.id,
                                                   m.ExtractedFact.key == "tone_summary")).all()
    assert len(tone) == 2 and all(t.value["evasive_checked"] for t in tone)

    roles = s.execute(select(m.Person.din, m.CompanyRole.role).join(m.CompanyRole, m.CompanyRole.person_id == m.Person.id)
                      .where(m.CompanyRole.company_id == c.id)).all()
    assert ("07363916", "independent_director") in roles  # DIN scan (the mocked LLM found no profiles)

    metrics = {r.metric: r for r in s.scalars(select(m.MetricValue).where(m.MetricValue.company_id == c.id))}
    assert set(metrics) == {"guidance_hit_rate", "tone_consistency", "transparency_score", "governance_score"}
    assert metrics["guidance_hit_rate"].value == 100.0 and metrics["guidance_hit_rate"].period_type == "TTM"
    assert metrics["tone_consistency"].value is None
    assert metrics["transparency_score"].value is not None
    gov = metrics["governance_score"]
    assert gov.meta["components"]["board_independence"]["score"] is not None
    assert gov.meta["people"]["resignations"]["cs_changes"] == 1  # unlinked announcement found by symbol

    # second run: nothing new is read, nothing duplicated
    calls = len(llm.calls)
    out2 = run_management(ISIN, session=s, llm=llm, as_of=date(2027, 7, 1))
    assert out2["guidance_new"] == 0 and len(llm.calls) == calls
    assert len(s.scalars(select(m.Guidance).where(m.Guidance.company_id == c.id)).all()) == 1


def test_run_management_without_llm(db_session):
    s = db_session
    c = _company(s)
    fx = load_fixture("clean_q2fy27_transcript")
    _doc(s, c, fx["page_list"], "transcript", datetime(2026, 11, 5, tzinfo=UTC), date(2026, 9, 30), "d" * 64)
    out = run_management(ISIN, session=s, use_llm=False, as_of=date(2026, 12, 10))
    assert out["status"] == "ok" and out["llm"] is False and out["guidance_new"] == 0
    tone = s.scalars(select(m.ExtractedFact).where(m.ExtractedFact.company_id == c.id,
                                                   m.ExtractedFact.key == "tone_summary")).one()
    assert tone.value["evasive_checked"] is False and tone.value["method"].startswith("wordlist")
    metrics = {r.metric: r.value for r in s.scalars(select(m.MetricValue).where(m.MetricValue.company_id == c.id))}
    assert metrics["guidance_hit_rate"] is None and len(metrics) == 4


def test_unknown_isin(db_session):
    assert run_management("INE0MGMT9999", session=db_session, use_llm=False)["status"] == "unknown_isin"


def test_store_module_fills_the_same_tables_as_the_full_run(db_session, fake_llm):
    s = db_session
    c = _company(s)
    fx = load_fixture("elecon_q2fy27_transcript")
    d = _doc(s, c, fx["page_list"], "transcript", datetime(2026, 10, 22, tzinfo=UTC), date(2026, 9, 30), "e" * 64)

    def facts(key):
        return s.scalars(select(m.ExtractedFact).where(m.ExtractedFact.document_id == d.id,
                                                       m.ExtractedFact.key == key)).all()

    for _ in range(2):  # a second import must not duplicate anything
        for module in ("management_tone", "guidance"):
            assert not store_module(s, d.id, module, fake_llm(_answers)).errors
    assert len(facts("tone_summary")) == 1
    assert len(s.scalars(select(m.Guidance).where(m.Guidance.company_id == c.id)).all()) == 1


def test_store_module_stores_nothing_after_an_error(db_session, fake_llm):
    s = db_session
    c = _company(s)
    fx = load_fixture("elecon_q2fy27_transcript")
    d = _doc(s, c, fx["page_list"], "transcript", datetime(2026, 10, 22, tzinfo=UTC), date(2026, 9, 30), "f" * 64)
    assert store_module(s, d.id, "guidance", fake_llm([])).errors
    assert not s.scalars(select(m.ExtractedFact).where(m.ExtractedFact.document_id == d.id)).all()
