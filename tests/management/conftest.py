from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from stockintel.llm.base import LLMError, LLMResult

FIXTURES = Path(__file__).parents[1] / "fixtures" / "management"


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
        return [[0.0] * 1024 for _ in texts]

    def model_for(self, task: str) -> str:
        return self.model

    def is_available(self, task=None) -> bool:
        return True


def load_fixture(name: str) -> dict[str, Any]:
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    pages = [""] * int(data["total_pages"])
    for k, v in data["pages"].items():
        pages[int(k) - 1] = v
    data["page_list"] = pages
    return data


@pytest.fixture
def fake_llm():
    return FakeLLM


@pytest.fixture(autouse=True)
def _no_finbert(monkeypatch):
    """Offline tests use the word-list tone method unless a test asks for something else."""
    from stockintel.extract import management_tone

    monkeypatch.setenv("STOCKINTEL_TONE_FINBERT", "0")
    management_tone.reset_scorer()
    yield
    management_tone.reset_scorer()
