"""Golden-set evaluation of extractors (run before any model or prompt change).

A case is a YAML file (format: ``tests/golden/README.md``)::

    case: gabriel_fy26_audit
    module: audit
    document:
      pages_file: tests/fixtures/documents/gabriel_fy26_auditor_pages.json   # {"pages": {"203": "..."}}
      company: Gabriel India Limited
      sections:                       # optional, else the extractor reads the whole text
        - {section_type: auditor_report_standalone, page_from: 203, page_to: 207}
    expected:
      - key: opinion
        value: {opinion_type: unmodified, basis: standalone}   # subset of the fact value
        page: 203
        quote: "In our opinion and to the best of our information"   # optional

Metrics: precision (matched predictions / validated predictions), recall (matched expected /
expected), quote-match rate (validated / all predictions, i.e. evidence found in the text),
page accuracy (matched pairs with the expected page).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from rapidfuzz import fuzz

from stockintel.core.config import REPO_ROOT
from stockintel.core.contracts import ExtractedFactRecord, SectionRecord
from stockintel.core.logging import get_logger
from stockintel.extract.base import ExtractionInput, ExtractionResult, get_extractor
from stockintel.extract.evidence import normalize_text
from stockintel.llm.base import LLM

log = get_logger(__name__)


@dataclass
class ExpectedFact:
    key: str | list[str]  # a list = any of these keys is correct (close categories, e.g. capacity / plant_commissioning)
    value: dict[str, Any] = field(default_factory=dict)
    page: int | None = None
    quote: str | None = None


@dataclass
class GoldenCase:
    case: str
    module: str
    inp: ExtractionInput
    expected: list[ExpectedFact]
    path: Path | None = None


@dataclass
class CaseMetrics:
    case: str
    module: str
    expected: int
    predicted: int  # validated facts
    rejected: int
    matched: int
    page_correct: int
    precision: float
    recall: float
    quote_match_rate: float
    page_accuracy: float
    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)


def _resolve(path: str, base: Path) -> Path:
    p = Path(path)
    if p.is_absolute():
        return p
    for root in (base, REPO_ROOT):
        if (root / p).exists():
            return root / p
    return REPO_ROOT / p


def load_pages(path: Path) -> list[str]:
    """Pages from JSON: {"pages": [...]} (index 0 = page 1) or {"pages": {"12": "...", ...}} (sparse)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    pages = data["pages"] if isinstance(data, dict) else data
    if isinstance(pages, dict):
        n = max(int(k) for k in pages)
        out = [""] * n
        for k, v in pages.items():
            out[int(k) - 1] = v
        return out
    return list(pages)


def _as_date(v: Any) -> date | None:
    if v is None or isinstance(v, date):
        return v
    return date.fromisoformat(str(v))


def load_case(path: Path | str) -> GoldenCase:
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc = data.get("document") or {}
    if "pages_file" in doc:
        pages = load_pages(_resolve(doc["pages_file"], path.parent))
    else:
        pages = [str(p) for p in doc.get("pages", [])]
    sections = [SectionRecord(**s) for s in doc.get("sections", [])]
    inp = ExtractionInput(
        pages=pages, sections=sections, doc_type=doc.get("doc_type"), company_name=doc.get("company"),
        title=doc.get("title"), period_end=_as_date(doc.get("period_end")), doc_date=_as_date(doc.get("doc_date")),
    )
    expected = [ExpectedFact(**e) for e in data.get("expected") or []]
    return GoldenCase(case=str(data.get("case") or path.stem), module=str(data["module"]), inp=inp, expected=expected, path=path)


def _value_match(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    for k, v in expected.items():
        a = actual.get(k)
        if a is None:
            return False
        if isinstance(v, str) or isinstance(a, str):
            ev, av = normalize_text(str(v)), normalize_text(str(a))
            if not (ev == av or ev in av or (len(ev) > 15 and fuzz.partial_ratio(ev, av) >= 85)):
                return False
        elif v != a:
            return False
    return True


def _fact_match(e: ExpectedFact, f: ExtractedFactRecord) -> bool:
    keys = e.key if isinstance(e.key, list) else [e.key]
    if f.key not in keys or not _value_match(e.value, f.value):
        return False
    if e.quote:
        return fuzz.partial_ratio(normalize_text(e.quote), normalize_text(f.evidence.quote)) >= 80
    return True


def evaluate_case(case: GoldenCase, result: ExtractionResult | Sequence[ExtractedFactRecord]) -> CaseMetrics:
    if isinstance(result, ExtractionResult):
        facts, rejected = list(result.facts), list(result.rejected)
    else:
        facts = [f for f in result if f.validated]
        rejected = [f for f in result if not f.validated]
    used: set[int] = set()
    matched = page_ok = 0
    missing = []
    for e in case.expected:
        hit = next((i for i, f in enumerate(facts) if i not in used and _fact_match(e, f)), None)
        if hit is None:
            missing.append(f"{e.key} {e.value}")
            continue
        used.add(hit)
        matched += 1
        if e.page is None or facts[hit].evidence.page == e.page:
            page_ok += 1
    extra = [f"{f.key} {f.value}" for i, f in enumerate(facts) if i not in used]
    total_pred = len(facts) + len(rejected)
    return CaseMetrics(
        case=case.case, module=case.module, expected=len(case.expected), predicted=len(facts), rejected=len(rejected),
        matched=matched, page_correct=page_ok,
        precision=round(matched / len(facts), 3) if facts else (1.0 if not case.expected else 0.0),
        recall=round(matched / len(case.expected), 3) if case.expected else 1.0,
        quote_match_rate=round(len(facts) / total_pred, 3) if total_pred else 1.0,
        page_accuracy=round(page_ok / matched, 3) if matched else 0.0,
        missing=missing, extra=extra,
    )


def summarize(metrics: Sequence[CaseMetrics]) -> dict[str, Any]:
    """Micro-averaged totals over all cases."""
    exp = sum(m.expected for m in metrics)
    pred = sum(m.predicted for m in metrics)
    rej = sum(m.rejected for m in metrics)
    mat = sum(m.matched for m in metrics)
    pok = sum(m.page_correct for m in metrics)
    return {
        "cases": len(metrics), "expected": exp, "predicted": pred, "rejected": rej, "matched": mat,
        "precision": round(mat / pred, 3) if pred else 0.0,
        "recall": round(mat / exp, 3) if exp else 0.0,
        "quote_match_rate": round(pred / (pred + rej), 3) if pred + rej else 0.0,
        "page_accuracy": round(pok / mat, 3) if mat else 0.0,
    }


def load_cases(golden_dir: Path | str) -> list[GoldenCase]:
    """All cases under ``golden_dir``. A case whose page file is missing is skipped with a warning
    (third-party page texts are kept only locally, not in the public repository)."""
    out = []
    for p in sorted(Path(golden_dir).rglob("*.yaml")):
        try:
            out.append(load_case(p))
        except FileNotFoundError as exc:
            log.warning("Golden case %s skipped: %s", p.name, exc)
    return out


def run_golden(golden_dir: Path | str, llm: LLM | None = None, *, module: str | None = None) -> dict[str, Any]:
    """Run every case in ``golden_dir`` (``*.yaml``, recursive) and return per-case and total metrics."""
    cases = load_cases(golden_dir)
    if module:
        cases = [c for c in cases if c.module == module]
    metrics = []
    for c in cases:
        result = get_extractor(c.module).run(c.inp, llm)
        metrics.append(evaluate_case(c, result))
    return {"cases": [asdict(m) for m in metrics], "total": summarize(metrics)}
