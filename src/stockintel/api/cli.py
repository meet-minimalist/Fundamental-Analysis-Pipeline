"""``stockintel web ...`` commands."""

from __future__ import annotations

import typer

from stockintel.core.config import get_settings

app = typer.Typer(help="Website (FastAPI + React)", no_args_is_help=True)

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


@app.command()
def serve(
    host: str | None = typer.Option(None, help="Bind address (default: settings.web.host = 127.0.0.1)"),
    port: int | None = typer.Option(None, help="Port (default: settings.web.port)"),
    reload: bool = typer.Option(False, help="Reload on code change (development)"),
) -> None:
    """Run the API and the built website (web/dist) with uvicorn."""
    import uvicorn

    web = get_settings().web
    host = host or web.host
    port = port or web.port
    if host not in _LOCAL_HOSTS:
        typer.secho(
            f"Warning: binding {host}. The site is for local use only; "
            "use this only inside a container whose port is published to 127.0.0.1.",
            fg=typer.colors.YELLOW,
        )
    typer.echo(f"StockIntel website on http://{'127.0.0.1' if host in _LOCAL_HOSTS else host}:{port}")
    uvicorn.run("stockintel.api.app:create_app", factory=True, host=host, port=port, reload=reload)


@app.command("demo-seed")
def demo_seed(
    url: str | None = typer.Option(
        None, help="Demo database URL (default: same server, database stockintel_demo)"
    ),
    data_root: str | None = typer.Option(None, help="Folder for demo report files (default: data/demo)"),
) -> None:
    """Fill the SEPARATE database stockintel_demo with fake DEMO companies (development only)."""
    from pathlib import Path

    from stockintel.api.demo_seed import seed

    result = seed(url, Path(data_root) if data_root else None)
    typer.echo(f"Demo data written: {result}")
