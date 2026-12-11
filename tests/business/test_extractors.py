"""Business extractors with a mocked LLM (fixed JSON) on trimmed real annual-report pages (ELECON FY26)."""

from __future__ import annotations

from datetime import date

import pytest

from stockintel.analytics.capital_allocation import rnd_by_year
from stockintel.analytics.order_book import order_book_points
from stockintel.extract.base import ExtractionInput
from stockintel.extract.business_profile import BusinessProfileExtractor
from stockintel.extract.capex import CapexExtractor
from stockintel.extract.customers import CustomersExtractor
from stockintel.extract.mna import MnaExtractor
from stockintel.extract.order_book import OrderBookExtractor
from stockintel.extract.supply_chain import SupplyChainExtractor
from stockintel.llm.base import LLMError

QUOTE_OB = ("The Company holds total unexecuted orders of about I 1,17,800 Lakhs (I 78,100 Lakhs for Gear "
            "Division and I 39,700 Lakhs for MHE Division) as on March 31, 2026.")
QUOTE_RND = "Research and development expenditure accounted through statement of profit and loss aggregates I 371 Lakhs"


def _inp(elecon_doc) -> ExtractionInput:
    pages, sections = elecon_doc
    return ExtractionInput(pages=pages, sections=sections, doc_type="annual_report", document_id=12, isin="INE205B01031",
                           company_name="Elecon Engineering", period_end=date(2026, 3, 31), title="Annual Report 2025-26")


def test_order_book_extractor_validates_and_rejects(elecon_doc, fake_llm):
    answer = {
        "order_book": [
            {"value_text": "I 1,17,800 Lakhs", "as_of_text": "March 31, 2026", "evidence": {"quote": QUOTE_OB, "page": 28}},
            # changed number: the fuzzy match passes, the number check must reject it
            {"value_text": "I 2,17,800 Lakhs", "as_of_text": "March 31, 2026",
             "evidence": {"quote": QUOTE_OB.replace("1,17,800", "2,17,800"), "page": 28}},
            # invented sentence
            {"value_text": "Rs 5,000 crore", "evidence": {"quote": "Our order book is Rs 5,000 crore, the highest ever.",
                                                         "page": 28}},
        ],
        "execution_periods": [{"text": "sustainable growth in coming years",
                               "evidence": {"quote": "This will help us to continue to have sustainable growth in "
                                                     "coming years.", "page": 27}}],  # wrong page: corrected to 28
    }
    llm = fake_llm(lambda messages: answer)
    res = OrderBookExtractor().run(_inp(elecon_doc), llm)
    assert res.windows == 1 and "=== Page 28 ===" in llm.calls[0][1]["content"]
    assert [f.key for f in res.facts] == ["order_book", "execution_period"]
    assert res.facts[1].evidence.page == 28
    assert len(res.rejected) == 2
    assert all(not f.validated for f in res.rejected)
    assert res.facts[0].prompt_version.startswith("order_book-")
    # code parses the validated fact: 1,17,800 lakh = 1,178 crore
    pts = order_book_points([{"key": f.key, "value": f.value, "period_end": f.period_end, "page": f.evidence.page}
                             for f in res.facts])
    assert pts[0].value_cr == pytest.approx(1178.0) and pts[0].as_of == date(2026, 3, 31)


def test_capex_extractor_reads_rnd_note(elecon_doc, fake_llm):
    answer = {"rnd": [{"value_text": "I 371 Lakhs", "kind": "revenue", "period_text": "March 31, 2026",
                       "evidence": {"quote": QUOTE_RND, "page": 89}}]}
    llm = fake_llm(lambda messages: answer if "=== Page 89 ===" in messages[1]["content"] else {})
    res = CapexExtractor().run(_inp(elecon_doc), llm)
    assert len(res.facts) == 1 and res.facts[0].key == "rnd_expense"
    out = rnd_by_year([{"key": "rnd_expense", "value": res.facts[0].value, "period_end": res.facts[0].period_end,
                        "page": 89}], [date(2026, 3, 31)])
    assert out[date(2026, 3, 31)]["value_cr"] == pytest.approx(3.71)


def test_customers_extractor_empty_answer_is_not_disclosed(elecon_doc, fake_llm):
    llm = fake_llm(lambda messages: {})
    res = CustomersExtractor().run(_inp(elecon_doc), llm)
    assert res.windows >= 1 and res.facts == [] and res.rejected == []
    assert "=== Page 125 ===" in "".join(c[1]["content"] for c in llm.calls)  # 'major customers' page selected


def test_llm_error_is_recorded_not_raised(elecon_doc, fake_llm):
    llm = fake_llm([LLMError("server down")] * 5)
    res = OrderBookExtractor().run(_inp(elecon_doc), llm)
    assert res.facts == [] and res.errors and "server down" in res.errors[0]


def test_keyword_pages_for_documents_without_sections(fake_llm):
    pages = ["Cover page", "Our order book stands at Rs 2,345 crore as of Q2 FY26", "Thank you", "Order inflow of "
             "Rs 600 crore in H1FY26"]
    inp = ExtractionInput(pages=pages, doc_type="presentation", company_name="X")
    windows = OrderBookExtractor().windows(inp, 4000)
    assert len(windows) == 1 and windows[0].pages == [2, 4]
    # whole document (no keyword filter) when nothing matches the profile keywords is still bounded
    assert BusinessProfileExtractor().select_ranges(ExtractionInput(pages=["nothing here"] * 3)) == []


@pytest.mark.parametrize(
    ("extractor", "answer", "keys"),
    [
        (BusinessProfileExtractor, {"products": [{"name": "Gearboxes"}], "plants": [{"location": "Vallabh Vidyanagar",
                                    "capacity_text": "n/a", "status": "operating"}],
                                    "market_share_claims": [{"market": "industrial gears", "rank_text": "largest"}]},
         ["product", "plant", "market_share_claim"]),
        (SupplyChainExtractor, {"raw_materials": [{"name": "steel castings"}], "suppliers": [{"name": "ABC Forge"}],
                                "consumption_splits": [{"imported_text": "12%", "indigenous_text": "88%"}]},
         ["raw_material", "consumption_split", "supplier"]),
        (CustomersExtractor, {"major_customers": [{"name": "NTPC", "share_text": "14%"}],
                              "no_major_customer": [], "exports": [{"share_text": "20%"}]},
         ["major_customer", "export_share"]),
        (MnaExtractor, {"deals": [{"deal_type": "acquisition", "counterparty": "Radicon", "value_text": "GBP 10 mn"}]},
         ["acquisition"]),
    ],
)
def test_items_mapping(extractor, answer, keys, fake_llm):
    # every item quotes the one page of the document, so all are validated
    page = ("The Company makes gearboxes at Vallabh Vidyanagar. Key raw material is steel castings bought from ABC "
            "Forge. NTPC contributed 14% of revenue and exports were 20%. Imported 12% and indigenous 88%. The "
            "Company acquired Radicon for GBP 10 mn. We are the largest maker of industrial gears in India.")
    ev = {"quote": page[:60], "page": 1}

    def add_ev(obj):
        return {k: [dict(i, evidence=ev) for i in v] for k, v in obj.items()}

    llm = fake_llm(lambda messages: add_ev(answer))
    inp = ExtractionInput(pages=[page], doc_type="presentation", company_name="X")
    ext = extractor()
    ext.keyword_pattern = ""  # read the page whatever its words
    res = ext.run(inp, llm)
    assert [f.key for f in res.facts] == keys  # one fact per key (same quote: dedupe is per key + quote)
    assert all(f.validated and f.evidence.page == 1 for f in res.facts)


def test_llm_unavailable_is_skipped_cleanly(monkeypatch):
    from stockintel.analytics import business_service as bs
    from stockintel.llm import gateway
    from stockintel.llm.gateway import LLMUnavailable

    def boom():
        raise LLMUnavailable("connection refused")

    monkeypatch.setattr(gateway, "get_llm", boom)
    llm, note = bs.llm_status()
    assert llm is None and "connection refused" in note
    assert bs.run_extractors(None, None) == {"status": "skipped", "reason": note}  # type: ignore[arg-type]
