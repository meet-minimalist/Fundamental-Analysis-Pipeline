"""Optional LLM narrative per report section, written from the fact pack only.

* The prompt (``llm.prompts``, name ``report_narrative``) gives the model one slice of the fact pack.
* Number check: every number in the model text must match a number of that slice (or of the whole
  fact pack, in a usual rendering: raw, rounded, in crore / lakh / billion, as a percentage).
  Sentences with any other number are dropped (``dropped`` in the result).
* Without a reachable LLM (task ``narrative``) every section is ``pending``; reports still build.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from stockintel.core.logging import get_logger
from stockintel.llm.base import LLM, LLMError
from stockintel.llm.prompts import PromptTemplate, register

log = get_logger(__name__)

TASK = "narrative"
MAX_SLICE_CHARS = 9000

NARRATIVE_PROMPT = register(PromptTemplate(
    name="report_narrative",
    description="Report narrative for one section, from the fact pack only.",
    system=(
        "You write one short section of a private equity-research note about an Indian listed company. "
        "Rules (strict):\n"
        "- Use ONLY the facts in the JSON below. Do not use outside knowledge. Do not guess.\n"
        "- Do not calculate. Copy numbers exactly as they appear in the JSON, or leave numbers out.\n"
        "- Write plain English, 3 to 6 sentences, no headings, no lists, no recommendations to buy or sell.\n"
        "- If the JSON has little information, say what is missing in one sentence.\n"
        "- Mention risks and red flags when the JSON has them."
    ),
    user=(
        "Company: {{ company }}\nSection: {{ section }} - {{ focus }}\n\n"
        "Facts (JSON):\n{{ facts }}"
    ),
))


class NarrativeOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str = Field(description="The section text: 3 to 6 plain sentences.")


SECTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "summary": ("overall picture: strengths, risks, what changed",
                ("scores", "flags", "changes", "valuation", "growth")),
    "business": ("business model, segments and growth", ("business", "growth", "financials")),
    "management": ("management credibility, tone, transparency", ("management",)),
    "financials": ("financial health compared with industry peers", ("metrics", "financials")),
    "valuation": ("valuation compared with history and peers", ("valuation", "price", "pe_history")),
    "third_party": ("views of brokers and industry reports compared with our data", ("third_party", "valuation")),
}

_NUM_RX = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?")
_SENT_RX = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def _walk_numbers(obj: Any, out: list[float], texts: list[str]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, int | float):
        out.append(float(obj))
    elif isinstance(obj, str):
        texts.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _walk_numbers(v, out, texts)
    elif isinstance(obj, list | tuple):
        for v in obj:
            _walk_numbers(v, out, texts)


def allowed_numbers(*objs: Any) -> list[float]:
    """Numbers that may appear in the narrative, in their usual renderings."""
    vals: list[float] = []
    texts: list[str] = []
    for o in objs:
        _walk_numbers(o, vals, texts)
    for t in texts:  # numbers inside strings (dates, titles, quotes)
        for tok in _NUM_RX.findall(t):
            try:
                vals.append(float(tok.replace(",", "")))
            except ValueError:
                pass
    out: set[float] = set()
    for v in vals:
        for x in (v, v / 1e7, v / 1e5, v / 1e9, v / 1e6, v * 100, abs(v)):
            out.add(x)
    out.update(float(i) for i in range(0, 13))  # small counts, months, quarters
    return sorted(out)


def _decimals(tok: str) -> int:
    return len(tok.split(".", 1)[1]) if "." in tok else 0


def number_ok(token: str, allowed: Iterable[float]) -> bool:
    """True when ``token`` equals an allowed number after rounding to the token's decimals."""
    try:
        t = float(token.replace(",", "").lstrip("+"))
    except ValueError:
        return True
    d = _decimals(token)
    tol = 0.5 * 10 ** (-d) + 1e-9
    return any(abs(abs(t) - abs(a)) <= tol for a in allowed)


def check_numbers(text: str, allowed: list[float]) -> tuple[str, list[str]]:
    """Drop sentences that contain a number not in ``allowed``. Returns (kept text, dropped sentences)."""
    kept, dropped = [], []
    for sentence in _SENT_RX.split(" ".join((text or "").split())):
        if not sentence:
            continue
        bad = [tok for tok in _NUM_RX.findall(sentence) if not number_ok(tok, allowed)]
        (dropped if bad else kept).append(sentence)
    return " ".join(kept).strip(), dropped


def section_slice(pack: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    sl = {k: pack.get(k) for k in keys if pack.get(k)}
    text = json.dumps(sl, ensure_ascii=False, default=str)
    if len(text) > MAX_SLICE_CHARS:  # keep it inside the context: drop long lists from the end
        for k in keys:
            v = sl.get(k)
            if isinstance(v, list) and len(v) > 5:
                sl[k] = v[:5]
        text = json.dumps(sl, ensure_ascii=False, default=str)
        if len(text) > MAX_SLICE_CHARS:
            sl = {k: sl[k] for k in list(sl)[:2]}
    return sl


def write_narrative(pack: dict[str, Any], llm: LLM | None = None, *, use_llm: bool = True,
                    sections: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
    """Narrative per section: {section: {status: ok|pending|error, text, dropped, model, prompt_version}}."""
    names = list(sections or SECTIONS)
    pending = {s: {"status": "pending", "text": "", "dropped": []} for s in names}
    if not use_llm:
        return pending
    if llm is None:
        try:
            from stockintel.llm.gateway import get_llm

            llm = get_llm()
            if not llm.is_available(TASK):
                return pending
        except Exception as exc:  # config error: treat as not available
            log.info("narrative: LLM not available (%s)", exc)
            return pending
    company = (pack.get("company") or {}).get("name") or ""
    whole = allowed_numbers(pack)
    out: dict[str, dict[str, Any]] = {}
    for name in names:
        focus, keys = SECTIONS[name]
        sl = section_slice(pack, keys)
        messages = NARRATIVE_PROMPT.render(company=company, section=name, focus=focus,
                                           facts=json.dumps(sl, ensure_ascii=False, default=str))
        try:
            res = llm.structured(TASK, messages, NarrativeOut)
        except LLMError as exc:
            log.warning("narrative %s failed: %s", name, exc)
            out[name] = {"status": "error", "text": "", "dropped": [], "error": str(exc)[:300]}
            continue
        allowed = sorted(set(allowed_numbers(sl)) | set(whole))
        text, dropped = check_numbers(res.text, allowed)
        try:
            model = llm.model_for(TASK)
        except Exception:
            model = None
        out[name] = {"status": "ok" if text else "error", "text": text, "dropped": dropped, "model": model,
                     "prompt_version": NARRATIVE_PROMPT.version}
    return out


# --------------------------------------------------------------------------- saved narratives

SAVED_MAX_AGE_DAYS = 45


def saved_path(root: Path | str, isin: str) -> Path:
    return Path(root) / "narratives" / f"{isin}.json"


def load_saved(root: Path | str, isin: str, as_of: date, pack: dict[str, Any]) -> dict[str, dict[str, Any]] | None:
    """Narrative written outside the pipeline LLM (``scripts/narratives.py``), or None.

    The numbers are checked again against the current ``pack``, so a sentence with an old number disappears."""
    path = saved_path(root, isin)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    age = (as_of - date.fromisoformat(data["as_of"])).days
    if not 0 <= age <= SAVED_MAX_AGE_DAYS:
        return None
    allowed = allowed_numbers({k: v for k, v in pack.items() if k != "narrative"})
    out: dict[str, dict[str, Any]] = {}
    for name in SECTIONS:
        text, dropped = check_numbers(data["sections"].get(name, ""), allowed)
        out[name] = {"status": "ok" if text else "pending", "text": text, "dropped": dropped,
                     "model": data.get("model"), "written_on": data["as_of"]}
    return out
