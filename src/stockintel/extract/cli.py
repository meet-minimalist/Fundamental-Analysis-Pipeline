"""``stockintel extract ...`` - run LLM extractors on stored documents, golden-set evaluation."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="LLM fact extraction with evidence: run, list, eval.", no_args_is_help=True)
console = Console()


@app.command("list")
def list_modules() -> None:
    """Show the registered extractors."""
    from stockintel.extract.base import EXTRACTORS, _load_builtin

    _load_builtin()
    table = Table("module", "doc types", "sections", "prompt version")
    for name, cls in sorted(EXTRACTORS.items()):
        table.add_row(name, ", ".join(cls.doc_types), ", ".join(cls.section_types) or "(whole document)", cls.prompt.version)
    console.print(table)


@app.command()
def run(
    module: str = typer.Option(..., "--module", help="audit | rating | reg30 | ..."),
    document_id: int = typer.Option(..., "--document-id"),
    persist: bool = typer.Option(True, "--persist/--no-persist", help="Write facts to extracted_fact"),
    include_rejected: bool = typer.Option(False, help="Also store facts whose evidence failed (validated=false)"),
) -> None:
    """Run one extractor on one stored document."""
    from stockintel.core.db import session_scope
    from stockintel.extract.base import ExtractionInput, get_extractor, persist_facts

    extractor = get_extractor(module)
    with session_scope() as s:
        inp = ExtractionInput.from_db(s, document_id)
        result = extractor.run(inp)
        if persist and inp.company_id is not None:
            n = persist_facts(s, result, company_id=inp.company_id, document_id=document_id, include_rejected=include_rejected)
            console.print(f"{n} facts stored.")
        elif persist:
            console.print("[yellow]Document has no company; facts not stored.[/yellow]")
    table = Table("ok", "key", "value", "page", "note")
    for f in result.facts + result.rejected:
        table.add_row("yes" if f.validated else "[red]no[/red]", f.key, json.dumps(f.value)[:70], str(f.evidence.page), (f.validation_note or "")[:40])
    console.print(table)
    console.print(f"model={result.model} prompt={result.prompt_version} windows={result.windows} seconds={result.seconds}")
    for e in result.errors:
        console.print(f"[red]{e}[/red]")


@app.command("eval")
def eval_golden(
    golden: Path = typer.Option(Path("tests/golden"), "--golden", help="Folder with golden-set YAML cases"),
    module: str | None = typer.Option(None, "--module"),
) -> None:
    """Run the golden set with the configured local LLM and print precision / recall / quote / page metrics."""
    from stockintel.extract.eval import run_golden

    report = run_golden(golden, module=module)
    table = Table("case", "expected", "predicted", "rejected", "precision", "recall", "quote match", "page acc.")
    for c in report["cases"]:
        table.add_row(c["case"], str(c["expected"]), str(c["predicted"]), str(c["rejected"]), str(c["precision"]),
                      str(c["recall"]), str(c["quote_match_rate"]), str(c["page_accuracy"]))
    console.print(table)
    console.print_json(json.dumps(report["total"]))
