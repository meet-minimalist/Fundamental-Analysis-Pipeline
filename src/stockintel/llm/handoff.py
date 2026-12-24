"""File handoff backend: an outside reader (a person, or a Claude Code session) answers LLM requests.

Two passes over the same extractor code:

1. ``RecordingLLM`` collects every request (prompt messages + JSON schema) and returns an empty
   answer. ``scripts/llm_handoff.py export`` writes the requests as files.
2. The reader writes one JSON answer file per request.
3. ``ReplayLLM`` returns those answers. The extractors then run as usual: speaker filters, quote
   validation against the page text, and storage with ``model`` = the reader's name.

A request key is a hash of the messages and the schema name, so a changed prompt or window gives
a new key and an old answer is never used for a different request.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from stockintel.llm.base import LLMError, LLMResult
from stockintel.llm.gateway import parse_json_text, schema_for

T = TypeVar("T", bound=BaseModel)

DEFAULT_MODEL = "claude-code"
DEFAULT_WINDOW_TOKENS = 24000


def request_key(task: str, messages: list[dict[str, str]], schema: type[BaseModel]) -> str:
    payload = json.dumps({"task": task, "schema": schema.__name__, "messages": messages}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def empty_answer[T: BaseModel](schema: type[T]) -> T:
    try:
        return schema()
    except ValidationError:
        return schema.model_construct()


@dataclass
class HandoffRequest:
    key: str
    task: str
    schema_name: str
    schema: dict[str, Any]
    messages: list[dict[str, str]]


@dataclass
class _HandoffBase:
    model: str = DEFAULT_MODEL
    window_tokens: int = DEFAULT_WINDOW_TOKENS  # read by Extractor.token_budget
    trusted_reader: bool = True  # read by Extractor.run

    def model_for(self, task: str) -> str:
        return self.model

    def is_available(self, task: str | None = "extract", **_: Any) -> bool:
        return True

    def embed(self, texts: list[str]) -> list[list[float]]:
        raise LLMError("The handoff backend has no embeddings")

    def complete(self, task: str, messages: list[dict[str, str]], *, schema: type[BaseModel] | None = None,
                 **options: Any) -> LLMResult:
        if schema is None:
            raise LLMError("The handoff backend answers only structured requests")
        obj = self.structured(task, messages, schema)
        return LLMResult(text=obj.model_dump_json(), model=self.model, data=obj.model_dump())

    def structured(self, task: str, messages: list[dict[str, str]], schema: type[T], **options: Any) -> T:
        raise NotImplementedError


@dataclass
class RecordingLLM(_HandoffBase):
    requests: list[HandoffRequest] = field(default_factory=list)

    def structured(self, task: str, messages: list[dict[str, str]], schema: type[T], **options: Any) -> T:
        key = request_key(task, messages, schema)
        self.requests.append(HandoffRequest(key, task, schema.__name__, schema_for(schema), messages))
        return empty_answer(schema)


@dataclass
class ReplayLLM(_HandoffBase):
    answers_dir: Path = Path("data/handoff/answers")
    used: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    def answer_path(self, key: str) -> Path:
        return self.answers_dir / f"{key}.json"

    def structured(self, task: str, messages: list[dict[str, str]], schema: type[T], **options: Any) -> T:
        key = request_key(task, messages, schema)
        path = self.answer_path(key)
        if not path.exists():
            self.missing.append(key)
            raise LLMError(f"no handoff answer for request {key}")
        try:
            data = parse_json_text(path.read_text(encoding="utf-8"))
            obj = schema.model_validate(data)
        except (ValueError, ValidationError) as exc:
            raise LLMError(f"handoff answer {key} does not match {schema.__name__}: {exc}"[:500]) from exc
        self.used.append(key)
        return obj
