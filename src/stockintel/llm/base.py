"""LLM interface used by every module. Implementations live in ``stockintel.llm.gateway``.

Backends: Ollama, any OpenAI-compatible server (Gemini), or files answered by an outside reader
(``stockintel.llm.handoff``; used with Claude Code sessions since December 2026).
Task names and models are configured in ``config/llm.yaml``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Backend not reachable, timeout, or output that does not match the schema."""


@dataclass
class LLMResult:
    text: str
    model: str
    data: dict[str, Any] | None = None  # parsed JSON when a schema was given
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    duration_s: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class LLM(Protocol):
    def complete(
        self,
        task: str,
        messages: list[dict[str, str]],
        *,
        schema: type[BaseModel] | None = None,
        **options: Any,
    ) -> LLMResult:
        """Run ``task`` (key in llm.yaml ``tasks``). With ``schema``, output is constrained to
        that JSON schema and ``LLMResult.data`` holds the parsed object."""
        ...

    def structured(self, task: str, messages: list[dict[str, str]], schema: type[T], **options: Any) -> T:
        """Like ``complete`` but returns a validated ``schema`` instance (raises LLMError)."""
        ...

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embeddings with the model in llm.yaml ``embedding``."""
        ...

    def model_for(self, task: str) -> str:
        """Model name configured for a task (stored with every extracted fact)."""
        ...
