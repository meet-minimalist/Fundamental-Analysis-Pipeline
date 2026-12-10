"""``stockintel docs ...`` - fetch, parse, split and process documents."""

from __future__ import annotations

import time
from datetime import date
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from stockintel.core.contracts import FilingRef

app = typer.Typer(help="Documents: fetch, parse, sections, process, search.", no_args_is_help=True)
console = Console()


def _ref(url: str, doc_type: str, isin: str | None, source: str | None, period_end: str | None, title: str | None) -> FilingRef:
    from stockintel.documents.fetch import source_for_url

    return FilingRef(
        url=url, doc_type=doc_type, source=source or source_for_url(url), isin=isin, title=title,
        period_end=date.fromisoformat(period_end) if period_end else None,
        period_type="FY" if period_end and doc_type == "annual_report" else None,
    )


@app.command()
def fetch(
    url: str = typer.Option(..., "--url"),
    doc_type: str = typer.Option("other", "--type", help="DocType value, for example annual_report"),
    isin: str | None = typer.Option(None, "--isin"),
    source: str | None = typer.Option(None, "--source", help="sources.yaml key (default: from the URL host)"),
    period_end: str | None = typer.Option(None, "--period-end", help="YYYY-MM-DD"),
) -> None:
    """Download a filing into the raw store (no database write)."""
    from stockintel.documents.fetch import db_sha_lookup, fetch_filing

    ref = _ref(url, doc_type, isin, source, period_end, None)
    try:
        res = fetch_filing(ref, isin or "_unknown", exists=db_sha_lookup)
    except Exception as exc:  # noqa: BLE001 - CLI reports any error
        console.print(f"[red]Fetch failed:[/red] {exc}")
        raise typer.Exit(1) from exc
    table = Table("file", "ext", "bytes", "sha256", "duplicate of")
    for f in res.files:
        table.add_row(str(f.path), f.ext, str(f.size), f.sha256[:16], str(f.duplicate_of or ""))
    console.print(table)


@app.command()
def parse(
    file: Path = typer.Argument(..., exists=True),
    deep: bool = typer.Option(False, "--deep", help="Docling layout/tables (slow, downloads models once)"),
    ocr: bool = typer.Option(True, "--ocr/--no-ocr"),
    show: int = typer.Option(0, help="Print the first N characters of each page"),
) -> None:
    """Parse a PDF/HTML/text file and show page statistics."""
    from stockintel.documents.parse import parse_file

    t0 = time.monotonic()
    doc = parse_file(file, deep=deep, ocr=ocr)
    m = doc.meta
    console.print(
        f"pages={len(doc.pages)} parser={doc.parser} status={m.get('status')} "
        f"scanned={m.get('scanned_pages')} ocr={m.get('ocr_pages')} seconds={time.monotonic() - t0:.2f}"
    )
    if m.get("error"):
        console.print(f"[red]{m['error']}[/red]")
    if show:
        for p in doc.pages:
            console.print(f"[bold]--- page {p.number}{' (scanned)' if p.is_scanned else ''}[/bold]")
            console.print(p.text[:show])


@app.command()
def sections(file: Path = typer.Argument(..., exists=True), ocr: bool = typer.Option(False, "--ocr/--no-ocr")) -> None:
    """Parse an annual report and list its sections."""
    from stockintel.documents.parse import parse_file
    from stockintel.documents.sections import split_sections

    t0 = time.monotonic()
    doc = parse_file(file, ocr=ocr)
    t1 = time.monotonic()
    recs = split_sections(doc)
    t2 = time.monotonic()
    table = Table("section", "pages", "conf", "title")
    for r in recs:
        table.add_row(r.section_type, f"{r.page_from}-{r.page_to}", f"{r.confidence:.2f}", (r.title or "")[:60])
    console.print(table)
    console.print(f"{len(doc.pages)} pages; parse {t1 - t0:.2f}s, sections {t2 - t1:.2f}s")


@app.command()
def process(
    url: str = typer.Option(..., "--url"),
    doc_type: str = typer.Option("other", "--type"),
    isin: str | None = typer.Option(None, "--isin"),
    source: str | None = typer.Option(None, "--source"),
    period_end: str | None = typer.Option(None, "--period-end", help="YYYY-MM-DD"),
    title: str | None = typer.Option(None, "--title"),
    deep: bool = typer.Option(False, "--deep"),
    embed: bool | None = typer.Option(None, "--embed/--no-embed", help="Default: embed when the LLM server answers"),
    force: bool = typer.Option(False, "--force", help="Process again even when known"),
) -> None:
    """Fetch -> parse -> sections -> chunks (-> embeddings), with database rows."""
    from stockintel.documents.service import process_document

    res = process_document(_ref(url, doc_type, isin, source, period_end, title), isin, deep=deep, embed=embed, force=force)
    console.print(
        f"document_id={res.document_id} status={res.status} type={res.doc_type} pages={res.pages} "
        f"scanned={len(res.scanned_pages)} sections={len(res.sections)} chunks={res.chunks} embedded={res.embedded} "
        f"timings={res.timings} {res.note}"
    )
    if res.status == "failed":
        raise typer.Exit(1)


@app.command()
def search(
    isin: str = typer.Option(..., "--isin"),
    query: str = typer.Option(..., "--query"),
    k: int = typer.Option(8),
    mode: str = typer.Option("hybrid", help="hybrid | semantic | keyword"),
) -> None:
    """Search the chunks of one company's documents."""
    from stockintel.core.db import session_scope
    from stockintel.documents.search import search as do_search
    from stockintel.llm.gateway import get_llm

    llm = get_llm()
    with session_scope() as s:
        hits = do_search(s, isin, query, k=k, mode=mode, llm=llm if llm.is_available(None) else None)
    table = Table("doc", "pages", "section", "score", "text")
    for h in hits:
        table.add_row(str(h.document_id), f"{h.page_from}-{h.page_to}", h.section_type or "", f"{h.score:.3f}", h.text[:90].replace("\n", " "))
    console.print(table)
