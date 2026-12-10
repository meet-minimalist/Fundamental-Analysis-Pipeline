"""Cheap token estimates (no tokenizer download).

Local models use different tokenizers. For English financial text, one token is about 3.5-4
characters. We use 3.5 to stay on the safe side when we split text to fit a context window.
"""

from __future__ import annotations

CHARS_PER_TOKEN = 3.5


def estimate_tokens(text: str) -> int:
    """Approximate number of tokens in ``text`` (conservative: slightly too high)."""
    if not text:
        return 0
    return max(1, int(len(text) / CHARS_PER_TOKEN + 0.5))


def chars_for_tokens(tokens: int) -> int:
    """Approximate number of characters that fit in ``tokens`` tokens."""
    return int(tokens * CHARS_PER_TOKEN)
