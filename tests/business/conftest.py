from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from stockintel.llm.base import LLMError, LLMResult

FIXTURES = Path(__file__).parents[1] / "fixtures" / "business"


def load_json(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeLLM:
    """Mocked LLM: fixed JSON answers (a list, or a function of the messages)."""

    def __init__(self, answers: list[Any] | Callable[[list[dict]], Any], model: str = "fake:1b"):
        self.answers = answers
        self.model = model
        self.calls: list[list[dict]] = []

    def complete(self, task, messages, *, schema=None, **options) -> LLMResult:
        self.calls.append(messages)
        if callable(self.answers):
            ans = self.answers(messages)
        else:
            if not self.answers:
                raise LLMError("no more answers")
            ans = self.answers.pop(0)
        if isinstance(ans, Exception):
            raise ans
        data = ans if isinstance(ans, dict) else json.loads(ans)
        if schema is not None:
            data = schema.model_validate(data).model_dump(mode="json")
        return LLMResult(text=json.dumps(data), model=self.model, data=data)

    def structured(self, task, messages, schema: type[BaseModel], **options):
        return schema.model_validate(self.complete(task, messages, schema=schema).data)

    def embed(self, texts, batch_size: int = 16):
        return [[0.0] * 8 for _ in texts]

    def model_for(self, task: str) -> str:
        return self.model

    def is_available(self, task: str | None = "extract", **kw) -> bool:
        return True


@pytest.fixture
def fake_llm():
    return FakeLLM


@pytest.fixture
def elecon_doc():
    """(pages, sections) of the trimmed ELECON FY26 annual report (only 4 real pages have text)."""
    from stockintel.core.contracts import SectionRecord

    data = load_json("elecon_ar_pages.json")
    pages = [""] * data["n_pages"]
    for k, v in data["pages"].items():
        pages[int(k) - 1] = v
    return pages, [SectionRecord(**s) for s in data["sections"]]


def fact(module: str, key: str, value: dict[str, Any], period_end: date | None = None, page: int | None = 1,
         **kw: Any) -> dict[str, Any]:
    return {"module": module, "key": key, "value": value, "period_end": period_end, "page": page,
            "quote": kw.get("quote", "q"), "document_id": kw.get("document_id", 1)}


def fin(items: dict[tuple[str, str, date], float], statement: dict[str, str] | None = None,
        basis: str = "consolidated") -> list[dict[str, Any]]:
    """Financial-fact dicts from {(line_item, period_type, period_end): value}."""
    statement = statement or {}
    out = []
    for (item, ptype, end), v in items.items():
        st = statement.get(item) or ("bs" if ptype == "I" else ("cf" if item in CF_ITEMS else "pl"))
        out.append({"period_end": end, "period_type": ptype, "basis": basis, "statement": st, "line_item": item,
                    "dimension": "", "value": v, "unit": "INR"})
    return out


CF_ITEMS = {"cash_from_operations", "purchase_of_ppe", "purchase_of_intangibles", "dividends_paid",
            "repayments_of_borrowings", "proceeds_from_borrowings", "proceeds_from_issuing_shares", "interest_paid"}
