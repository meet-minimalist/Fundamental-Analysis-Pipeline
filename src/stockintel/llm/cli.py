"""``stockintel llm ...`` - check and try the local LLM server."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from stockintel.llm.base import LLMError

app = typer.Typer(help="Local LLM gateway (Ollama / OpenAI-compatible): ping, models, try.", no_args_is_help=True)
console = Console()


@app.command()
def ping() -> None:
    """Check that each configured LLM backend answers."""
    from stockintel.llm.gateway import OllamaBackend, get_llm

    llm = get_llm()
    table = Table("backend", "kind", "url", "status")
    any_ok = False
    for name in llm.config.get("backends") or {}:
        b = llm.backend(name)
        ok = b.ping()
        any_ok |= ok
        extra = ""
        if ok and isinstance(b, OllamaBackend):
            extra = f" (Ollama {b.version() or '?'})"
        table.add_row(name, b.kind, b.base_url, ("[green]up[/green]" if ok else "[red]down[/red]") + extra)
    console.print(table)
    if not any_ok:
        raise typer.Exit(1)


@app.command()
def models() -> None:
    """Show the model of each task and whether the server has it."""
    from stockintel.llm.gateway import get_llm

    llm = get_llm()
    available: dict[str, set[str] | None] = {}
    for name in llm.config.get("backends") or {}:
        try:
            available[name] = set(llm.backend(name).list_models())
        except LLMError:
            available[name] = None
    table = Table("task", "backend", "model", "on server")
    rows = [(t, llm.task_config(t).backend, llm.task_config(t).model) for t in llm.config.get("tasks") or {}]
    emb = llm.config.get("embedding") or {}
    rows.append(("embedding", emb.get("backend", llm.default_backend), llm.embedding_model))
    for task, backend, model in rows:
        have = available.get(backend)
        if have is None:
            status = "[yellow]server down[/yellow]"
        else:
            found = model in have or f"{model}:latest" in have
            status = "[green]yes[/green]" if found else "[red]no[/red]"
        table.add_row(task, backend, model, status)
    console.print(table)


@app.command("try")
def try_task(
    task: str = typer.Option("extract", "--task", help="Task name in config/llm.yaml"),
    text: str | None = typer.Option(None, "--text", help="Text to read"),
    file: Path | None = typer.Option(None, "--file", help="Text file or PDF to read (first pages)"),
    max_items: int = typer.Option(8, help="Maximum number of facts"),
    pages: int = typer.Option(3, help="Pages to read from a PDF"),
) -> None:
    """Extract free-form facts with evidence from a short text, and check the evidence."""
    from stockintel.extract.evidence import validate_evidence
    from stockintel.llm.gateway import get_llm
    from stockintel.llm.prompts import GENERIC_FACTS, page_marker
    from stockintel.llm.schemas import GenericFacts

    if file is not None:
        if file.suffix.lower() == ".pdf":
            from stockintel.documents.parse import parse_pdf

            parsed = parse_pdf(file, ocr=False)
            page_texts = [p.text for p in parsed.pages[:pages]]
        else:
            page_texts = [file.read_text(encoding="utf-8", errors="replace")]
    elif text:
        page_texts = [text]
    else:
        raise typer.BadParameter("Give --text or --file")
    body = "\n\n".join(f"{page_marker(i)}\n{t}" for i, t in enumerate(page_texts, 1))
    messages = GENERIC_FACTS.render(text=body, title=file.name if file else "", max_items=max_items)
    llm = get_llm()
    try:
        result = llm.complete(task, messages, schema=GenericFacts)
    except LLMError as exc:
        console.print(f"[red]LLM error:[/red] {exc}")
        raise typer.Exit(1) from exc
    facts = GenericFacts.model_validate(result.data)
    out = []
    for f in facts.facts:
        check = validate_evidence(f.evidence.quote, f.evidence.page, page_texts)
        out.append(
            {
                "key": f.key,
                "value": f.value,
                "quote": f.evidence.quote,
                "page": f.evidence.page,
                "evidence_ok": check.ok,
                "evidence_note": check.note,
            }
        )
    console.print_json(
        json.dumps(
            {
                "model": result.model,
                "prompt_version": GENERIC_FACTS.version,
                "seconds": result.duration_s,
                "facts": out,
            }
        )
    )
