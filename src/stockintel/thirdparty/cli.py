"""``stockintel thirdparty ...`` - broker / industry report discovery through local SearXNG."""

from __future__ import annotations

import json

import typer
from rich.console import Console

app = typer.Typer(help="Third-party research discovery (local SearXNG)", no_args_is_help=True)
console = Console()


@app.command("ping")
def ping_cmd() -> None:
    """Check that the local SearXNG answers with JSON."""
    from stockintel.thirdparty.searxng import SearxngClient

    with SearxngClient() as c:
        res = c.search("test")
    console.print(f"SearXNG: {res.status}" + (f" ({res.error})" if res.error else ""))


@app.command("search")
def search_cmd(query: str = typer.Argument(..., help="Search text")) -> None:
    """Run one search and show allowed report links."""
    from stockintel.thirdparty.discovery import classify_url
    from stockintel.thirdparty.searxng import SearxngClient

    with SearxngClient() as c:
        res = c.search(query)
    console.print(f"status: {res.status}; results: {len(res.results)}")
    for r in res.results:
        cls = classify_url(r.url)
        console.print(f"{'[green]ALLOWED[/green]' if cls else '       '} {r.title[:80]} - {r.url}")


@app.command("discover")
def discover_cmd(isin: list[str] = typer.Option(None, "--isin", help="Company ISIN (repeat for more)"),
                 pilot: bool = typer.Option(False, "--pilot", help="All pilot companies"),
                 max_fetch: int = typer.Option(5, help="PDFs to fetch per company")) -> None:
    """Find, fetch and summarise reports for companies."""
    from sqlalchemy import select

    from stockintel.core import models as m
    from stockintel.core.db import session_scope
    from stockintel.thirdparty.service import discover

    if not isin and not pilot:
        raise typer.BadParameter("give --isin or --pilot")
    if pilot:
        with session_scope() as s:
            isin = [i for (i,) in s.execute(select(m.Company.isin).where(m.Company.in_pilot.is_(True)))]
    for i in isin:
        res = discover(i, max_fetch=max_fetch)
        console.print_json(json.dumps(res, default=str))
        if res["status"] == "unavailable":
            console.print("[yellow]SearXNG is not running; see deploy/searxng/README.md[/yellow]")
            break
