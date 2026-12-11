"""Compare local LLMs on the golden set (extraction quality, speed, failures).

Usage (models must already be pulled in Ollama):

    .venv/Scripts/python scripts/compare_models.py qwen3:4b gemma3:4b --backend ollama \
        --num-ctx 8192 --max-output 2048 --out data/runs/model_eval

Each model runs every case in tests/golden/cases with the 'extract' task settings of
config/llm.yaml (only the model name and the server change). Writes <out>.json and <out>.md.
Use "--think on" to let reasoning models think before they answer (slower).
"""

from __future__ import annotations

import argparse
import copy
import json
import time
from dataclasses import asdict
from pathlib import Path

from stockintel.core.config import load_yaml
from stockintel.extract.base import get_extractor
from stockintel.extract.eval import evaluate_case, load_cases, summarize
from stockintel.llm.gateway import LLMGateway


def gateway_for(model: str, base_url: str | None, think: str, backend: str | None = None,
                num_ctx: int | None = None, max_output: int | None = None,
                num_gpu: int | None = None) -> LLMGateway:
    """config/llm.yaml with only the test settings changed (the file itself is not changed)."""
    cfg = copy.deepcopy(load_yaml("llm"))
    for task in ("extract", "classify"):
        tc = cfg["tasks"][task]
        tc["model"] = model
        if backend:
            tc["backend"] = backend
        if num_ctx:  # also limits the text window: window = num_ctx - max_output - prompt overhead
            tc["num_ctx"] = num_ctx
        if max_output:
            tc["max_output_tokens"] = max_output
        if num_gpu is not None:  # Ollama: number of layers on the GPU (99 = all)
            tc["options"] = {**(tc.get("options") or {}), "num_gpu": num_gpu}
        if think != "auto":
            tc["think"] = think == "on"
    if base_url:
        cfg["backends"][cfg["tasks"]["extract"]["backend"]]["base_url"] = base_url
    return LLMGateway(cfg)


def run_model(model: str, cases: list, base_url: str | None, think: str, **settings) -> dict:
    llm = gateway_for(model, base_url, think, **settings)
    rows, metrics = [], []
    t_all = time.perf_counter()
    for case in cases:
        t0 = time.perf_counter()
        error = None
        try:
            result = get_extractor(case.module).run(case.inp, llm)
            m = evaluate_case(case, result)
            errors = list(getattr(result, "errors", []) or [])
        except Exception as exc:  # a model that breaks must not stop the comparison
            error, errors = f"{type(exc).__name__}: {exc}"[:300], []
            m = evaluate_case(case, [])
        secs = time.perf_counter() - t0
        metrics.append(m)
        rows.append({**asdict(m), "seconds": round(secs, 1), "error": error, "window_errors": errors[:5]})
        print(f"  {model:40s} {case.case:36s} P={m.precision:.2f} R={m.recall:.2f} "
              f"quote={m.quote_match_rate:.2f} {secs:6.1f}s {error or ''}", flush=True)
    total = summarize(metrics)
    total["seconds"] = round(time.perf_counter() - t_all, 1)
    total["failed_cases"] = sum(1 for r in rows if r["error"])
    total["window_errors"] = sum(len(r["window_errors"]) for r in rows)
    p, r = total["precision"], total["recall"]
    total["f1"] = round(2 * p * r / (p + r), 3) if p + r else 0.0
    return {"model": model, "think": think, "total": total, "cases": rows}


def to_markdown(results: list[dict]) -> str:
    lines = ["# Model comparison on the golden set", "",
             "| model | think | F1 | precision | recall | quote match | page acc. | failed cases | seconds |",
             "|---|---|---|---|---|---|---|---|---|"]
    for res in sorted(results, key=lambda x: -x["total"]["f1"]):
        t = res["total"]
        lines.append(f"| {res['model']} | {res['think']} | {t['f1']} | {t['precision']} | {t['recall']} | "
                     f"{t['quote_match_rate']} | {t['page_accuracy']} | {t['failed_cases']} | {t['seconds']} |")
    lines += ["", "## Per case (recall / precision / seconds)", ""]
    names = [c["case"] for c in results[0]["cases"]] if results else []
    lines.append("| case | " + " | ".join(r["model"] for r in results) + " |")
    lines.append("|---|" + "---|" * len(results))
    for i, name in enumerate(names):
        cells = []
        for res in results:
            c = res["cases"][i]
            cells.append(f"R {c['recall']} / P {c['precision']} / {c['seconds']}s" + (" (error)" if c["error"] else ""))
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("models", nargs="+")
    ap.add_argument("--golden", default="tests/golden/cases")
    ap.add_argument("--module", default=None)
    ap.add_argument("--base-url", default=None, help="Server URL of the backend (default: config/llm.yaml)")
    ap.add_argument("--backend", default=None, help="Backend name from llm.yaml, e.g. ollama (default: as configured)")
    ap.add_argument("--num-ctx", type=int, default=None, help="Context size; also sets the text window size")
    ap.add_argument("--max-output", type=int, default=None, help="Max output tokens per answer")
    ap.add_argument("--num-gpu", type=int, default=None, help="Ollama: layers on the GPU (99 = all)")
    ap.add_argument("--think", choices=("auto", "on", "off"), default="auto")
    ap.add_argument("--out", default="data/runs/model_eval")
    args = ap.parse_args()

    cases = load_cases(args.golden)
    if args.module:
        cases = [c for c in cases if c.module == args.module]
    print(f"{len(cases)} golden cases")
    results = []
    for model in args.models:
        results.append(run_model(model, cases, args.base_url, args.think, backend=args.backend,
                                 num_ctx=args.num_ctx, max_output=args.max_output, num_gpu=args.num_gpu))
        Path(args.out + ".json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    Path(args.out + ".md").write_text(to_markdown(results), encoding="utf-8")
    print(to_markdown(results))


if __name__ == "__main__":
    main()
