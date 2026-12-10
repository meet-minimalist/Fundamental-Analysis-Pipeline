"""Versioned prompt templates (Jinja2).

Every prompt has a stable ``version`` = ``<name>-<8 hex chars of the template hash>``. A change
of the template text gives a new version automatically, so stored facts show which prompt made
them (``extracted_fact.prompt_version``, max 32 characters).

Usage::

    from stockintel.llm.prompts import PromptTemplate, register

    MY_PROMPT = register(PromptTemplate(
        name="my_module",
        system="You read Indian annual reports. " + EVIDENCE_RULES,
        user="Section: {{ section }}\\n\\n{{ text }}",
    ))
    messages = MY_PROMPT.render(section="mdna", text=page_text)
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from jinja2 import Environment, StrictUndefined, Template

_ENV = Environment(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=False)

MAX_VERSION_LEN = 32  # column size of extracted_fact.prompt_version

# Shared instruction blocks. Changing them changes the version of every prompt that uses them.
EVIDENCE_RULES = """Evidence rules (strict):
- Use only the document text that you receive. Do not use outside knowledge. Do not guess.
- Each item must have "evidence" with "quote" and "page".
- "quote" must be copied exactly from the text: the same words, in the same order. Do not
  paraphrase, do not translate, do not fix spelling. Keep it short: one sentence or one table
  row (10 to 60 words). Do not join text from different places.
- "page" is the number N of the nearest "=== Page N ===" line above the quote.
- Do not calculate numbers. Copy amounts and dates exactly as written.
- If the text does not contain the information, return an empty list. Do not invent items."""

PAGE_MARKER = "=== Page {n} ==="


def page_marker(n: int) -> str:
    return PAGE_MARKER.format(n=n)


@dataclass(frozen=True)
class PromptTemplate:
    """A system + user message pair. Render with ``render(**context)``."""

    name: str
    system: str
    user: str
    description: str = ""
    _compiled: tuple[Template, Template] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.name or len(self.name) > MAX_VERSION_LEN - 9:
            raise ValueError(f"Prompt name must have 1-{MAX_VERSION_LEN - 9} characters: {self.name!r}")
        object.__setattr__(self, "_compiled", (_ENV.from_string(self.system), _ENV.from_string(self.user)))

    @property
    def digest(self) -> str:
        return hashlib.sha256(f"{self.system}\x00{self.user}".encode()).hexdigest()[:8]

    @property
    def version(self) -> str:
        return f"{self.name}-{self.digest}"

    def render(self, **context: Any) -> list[dict[str, str]]:
        system_t, user_t = self._compiled
        return [
            {"role": "system", "content": system_t.render(**context).strip()},
            {"role": "user", "content": user_t.render(**context).strip()},
        ]


_REGISTRY: dict[str, PromptTemplate] = {}


def register(template: PromptTemplate) -> PromptTemplate:
    """Add a template to the registry (same name + same text is fine; other text is an error)."""
    old = _REGISTRY.get(template.name)
    if old is not None and old.version != template.version:
        raise ValueError(f"Prompt '{template.name}' is already registered with other text")
    _REGISTRY[template.name] = template
    return template


def get_prompt(name: str) -> PromptTemplate:
    try:
        return _REGISTRY[name]
    except KeyError as exc:
        raise KeyError(f"Unknown prompt '{name}'. Known: {', '.join(sorted(_REGISTRY))}") from exc


def list_prompts() -> list[PromptTemplate]:
    return [_REGISTRY[k] for k in sorted(_REGISTRY)]


# --------------------------------------------------------------------------- generic prompts

GENERIC_FACTS = register(
    PromptTemplate(
        name="generic_facts",
        description="Free-form key facts with evidence (used by `stockintel llm try`).",
        system=(
            "You extract facts from documents of Indian listed companies for an investment "
            "analyst. Return the most important facts (maximum {{ max_items }}).\n\n" + EVIDENCE_RULES
        ),
        user="{% if title %}Document: {{ title }}\n\n{% endif %}{{ text }}",
    )
)

CLASSIFY_DOCUMENT = register(
    PromptTemplate(
        name="classify_document",
        description="Document type from the first pages (fallback when rules are not sure).",
        system=(
            "You classify documents filed by Indian listed companies with the stock exchanges. "
            "Choose exactly one doc_type from this list: {{ doc_types | join(', ') }}. "
            "Use 'other' when no type fits. Give a short reason."
        ),
        user="{% if title %}Title: {{ title }}\n\n{% endif %}First pages:\n{{ text }}",
    )
)
