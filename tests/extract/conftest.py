from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from stockintel.llm.base import LLMError, LLMResult

FIXTURES = Path(__file__).parents[1] / "fixtures" / "documents"


class FakeLLM:
    """Mocked LLM: returns fixed JSON per call (a list of answers, or a function of the messages)."""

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
        return [[0.01 * (i % 7)] * 1024 for i, _ in enumerate(texts)]

    def model_for(self, task: str) -> str:
        return self.model


@pytest.fixture
def fake_llm():
    return FakeLLM


@pytest.fixture
def gabriel_pages() -> list[str]:
    data = json.loads((FIXTURES / "gabriel_fy26_auditor_pages.json").read_text(encoding="utf-8"))["pages"]
    out = [""] * max(int(k) for k in data)
    for k, v in data.items():
        out[int(k) - 1] = v
    return out
