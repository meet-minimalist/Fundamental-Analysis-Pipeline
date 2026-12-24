"""Order-book facts (module 12): order book, order inflow, execution period, large orders.

Reads investor presentations, earnings-call transcripts, the annual-report MD&A / directors' report
(pages that mention orders) and Reg 30 PDFs. Only run for order-driven companies
(``analytics.order_book.is_order_driven``).

Fact keys: ``order_book`` (value_text, as_of_text, segment), ``order_inflow`` (value_text, period_text),
``execution_period`` (text), ``large_order`` (customer, value_text, scope). Values stay text; code parses
amounts and dates (``analytics.order_book.parse_amounts`` / ``parse_as_of``).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from stockintel.extract.base import ExtractionInput, Extractor, FactDraft, TextWindow, register_extractor
from stockintel.extract.business_profile import KeywordPagesMixin
from stockintel.llm.prompts import EVIDENCE_RULES, PromptTemplate, register
from stockintel.llm.schemas import EvidenceItem

_KEYWORDS = r"order\s*(book|backlog|inflow|intake|pipeline)|unexecuted|orders? (in hand|on hand|received|won)|L1"
_AR_KEYWORDS = _KEYWORDS + r"|\b(received|secured|bagged|won)\b[^.]{0,60}\borders?\b|orders?\s+(worth|valued|aggregating)"


class OrderBook(EvidenceItem):
    value_text: str = Field(description="Order book amount as written, with currency and unit.")
    as_of_text: str | None = Field(default=None, description="Date or period as written, e.g. '30th September 2025'.")
    segment: str | None = Field(default=None, description="Segment, if the value is for one segment only.")


class OrderInflow(EvidenceItem):
    value_text: str
    period_text: str | None = None


class ExecutionPeriod(EvidenceItem):
    text: str = Field(description="Execution period as written, e.g. 'to be executed over 18-24 months'.")


class LargeOrder(EvidenceItem):
    customer: str | None = None
    value_text: str | None = None
    scope: str | None = None


class OrderBookOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    order_book: list[OrderBook] = Field(default_factory=list)
    order_inflows: list[OrderInflow] = Field(default_factory=list)
    execution_periods: list[ExecutionPeriod] = Field(default_factory=list)
    large_orders: list[LargeOrder] = Field(default_factory=list)


ORDER_BOOK_PROMPT = register(
    PromptTemplate(
        name="order_book",
        description="Order book, inflows, execution period, large orders.",
        system=(
            "You read documents of an Indian listed company that works on orders (capital goods, construction, "
            "engineering, defence). Find facts about its orders. Definitions:\n"
            "- order_book: the value of orders NOT YET EXECUTED on a date (also called order backlog, unexecuted "
            "orders, orders in hand). Example: 'Order book of Rs 5,976 Cr as on 30th Sept 2026'. If the text "
            "gives a split by segment or business, add one item per segment with 'segment' set, and one for the "
            "total.\n"
            "- order_inflows: the value of NEW orders received IN a period (order intake, orders secured, new "
            "orders). Example: 'Secured orders worth Rs 1,207 Cr during Q2FY27'. This is not the order book.\n"
            "- execution_periods: how long the order book takes to execute (e.g. 'executable over 18-24 months').\n"
            "- large_orders: one single named order: customer or project, value, scope. Example: 'single largest "
            "order of Rs 504 Cr for the Kaiga 5 & 6 projects'.\n"
            "Do not return revenue, turnover, capacity or market size as orders. Charts in presentations often "
            "show numbers without words: use a number only when the text near it says what it is.\n"
            "If the text has none of these facts, return empty lists.\n\n" + EVIDENCE_RULES
        ),
        user="Company: {{ company }}\nDocument: {{ doc_type }} {{ title }}\nSection: {{ section }}\n\n{{ text }}",
    )
)


@register_extractor
class OrderBookExtractor(KeywordPagesMixin, Extractor):
    module = "order_book"
    doc_types = ("presentation", "transcript", "annual_report", "reg30_event")
    section_types = ("mdna", "directors_report")
    page_filters = {"mdna": _AR_KEYWORDS, "directors_report": _AR_KEYWORDS}
    keyword_pattern = _KEYWORDS
    max_keyword_pages = 20
    output_schema = OrderBookOutput
    prompt = ORDER_BOOK_PROMPT

    def items(self, output: Any, window: TextWindow, inp: ExtractionInput) -> list[FactDraft]:
        out: OrderBookOutput = output
        drafts: list[FactDraft] = []
        for ob in out.order_book:
            key = "order_book_segment" if ob.segment else "order_book"
            drafts.append(FactDraft(key, ob.model_dump(exclude={"evidence"}, exclude_none=True), ob.evidence))
        for k, items in (("order_inflow", out.order_inflows), ("execution_period", out.execution_periods),
                         ("large_order", out.large_orders)):
            drafts += [FactDraft(k, it.model_dump(exclude={"evidence"}, exclude_none=True), it.evidence) for it in items]
        return drafts
