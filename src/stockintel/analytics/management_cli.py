"""CLI of the management module (mount as ``stockintel management``).

    management run --isin INE205B01031 [--no-llm] [--force]
    management run --pilot
    management ledger --isin INE205B01031
    management tone --isin INE205B01031
"""

from __future__ import annotations

import json

import typer
from sqlalchemy import select

from stockintel.core import models as m
from stockintel.core.db import session_scope

app = typer.Typer(help="Management: guidance ledger, tone, transparency, people, governance.", no_args_is_help=True)


def _company(s, isin: str) -> m.Company:
    company = s.scalar(select(m.Company).where(m.Company.isin == isin.upper()))
    if company is None:
        typer.echo(f"Unknown ISIN {isin}")
        raise typer.Exit(1)
    return company


@app.command()
def run(
    isin: str = typer.Option(None, help="ISIN of one company."),
    pilot: bool = typer.Option(False, "--pilot", help="All pilot companies."),
    no_llm: bool = typer.Option(False, "--no-llm", help="Skip LLM steps."),
    force: bool = typer.Option(False, "--force", help="Read documents again with the LLM."),
) -> None:
    """Run tone, guidance, people, ledger and the four management metrics."""
    from stockintel.analytics.management_service import run_management, run_pilot

    if not isin and not pilot:
        raise typer.BadParameter("give --isin or --pilot")
    use_llm = False if no_llm else None
    results = run_pilot(use_llm=use_llm, force=force) if pilot else [run_management(isin.upper(), use_llm=use_llm,
                                                                                   force=force)]
    for r in results:
        typer.echo(json.dumps(r, default=str))


@app.command()
def ledger(isin: str = typer.Option(..., help="ISIN of the company.")) -> None:
    """Show the guidance ledger of a company."""
    with session_scope() as s:
        company = _company(s, isin)
        rows = s.scalars(select(m.Guidance).where(m.Guidance.company_id == company.id).order_by(m.Guidance.made_on))
        n = 0
        for g in rows:
            n += 1
            nums = f"{g.target_low}-{g.target_high} {g.unit or ''}".strip() if g.target_low or g.target_high else ""
            rep = len((g.resolution or {}).get("repeated_in") or [])
            typer.echo(f"{g.made_on}  {g.metric:20s} due {g.due_period_end}  {g.status:12s} {nums:18s} "
                       f"repeats {rep}  {g.target_text[:70]}")
            actual = (g.resolution or {}).get("actual")
            if actual is not None:
                typer.echo(f"{'':12s}actual {actual} ({(g.resolution or {}).get('how', '')})")
        if not n:
            typer.echo("No guidance rows.")
        hr = s.execute(select(m.MetricValue.value, m.MetricValue.meta).where(
            m.MetricValue.company_id == company.id, m.MetricValue.metric == "guidance_hit_rate")
            .order_by(m.MetricValue.period_end.desc()).limit(1)).first()
        if hr:
            typer.echo(f"guidance_hit_rate = {hr[0]}  {json.dumps((hr[1] or {}).get('counts'))}")


@app.command(name="tone")
def tone_cmd(isin: str = typer.Option(..., help="ISIN of the company.")) -> None:
    """Show tone per transcript and the tone_consistency metric."""
    with session_scope() as s:
        company = _company(s, isin)
        rows = s.execute(select(m.ExtractedFact.period_end, m.ExtractedFact.key, m.ExtractedFact.value,
                                m.ExtractedFact.quote, m.ExtractedFact.page)
                         .where(m.ExtractedFact.company_id == company.id, m.ExtractedFact.module == "management_tone")
                         .order_by(m.ExtractedFact.period_end)).all()
        for pe, key, v, quote, page in rows:
            if key == "tone_summary":
                typer.echo(f"{pe}  tone {v.get('tone_score')}  remarks {v.get('remarks_tone')}  answers "
                           f"{v.get('answers_tone')}  hedging {v.get('hedging_rate')}  evasive {v.get('evasive_count')}"
                           f"  [{v.get('method')}]")
            elif key == "evasive_answer":
                typer.echo(f"{'':12s}evasive ({v.get('kind')}): {v.get('question')} - p{page}: {(quote or '')[:100]}")
        tc = s.execute(select(m.MetricValue.value, m.MetricValue.meta).where(
            m.MetricValue.company_id == company.id, m.MetricValue.metric == "tone_consistency")
            .order_by(m.MetricValue.period_end.desc()).limit(1)).first()
        if tc:
            meta = tc[1] or {}
            typer.echo(f"tone_consistency = {tc[0]}  agreement {meta.get('agreement')}  stability {meta.get('stability')}"
                       f"  {meta.get('reason', '')}")
