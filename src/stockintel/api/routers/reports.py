"""Reports library: list, rendered Markdown and file download."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from markdown_it import MarkdownIt

from stockintel.api import convert
from stockintel.api import queries as q
from stockintel.api.deps import SessionDep
from stockintel.api.files import OutsideReportsError, resolve_report_file
from stockintel.api.schemas import Page, ReportDetail, ReportOut

router = APIRouter(prefix="/reports", tags=["reports"])

_MEDIA = {"md": "text/markdown; charset=utf-8", "pdf": "application/pdf"}


def render_markdown(text: str) -> str:
    """Markdown to HTML. Raw HTML in the source is escaped; unsafe link schemes are refused."""
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
    md.enable(["table", "strikethrough"])
    return md.render(text)


@router.get("", response_model=Page[ReportOut])
def list_reports(
    *,
    kind: Annotated[str | None, Query(description="company | weekly_digest | alerts")] = None,
    isin: Annotated[str | None, Query()] = None,
    q_: Annotated[str | None, Query(alias="q")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 50,
    session: SessionDep,
) -> Page[ReportOut]:
    rows, total = q.reports(session, kind=kind, isin=isin, q=q_, page=page, page_size=page_size)
    return Page[ReportOut](
        items=[convert.report_out(r, c) for r, c in rows], total=total, page=page, page_size=page_size
    )


@router.get("/{report_id}", response_model=ReportDetail)
def report_detail(*, report_id: int, session: SessionDep) -> ReportDetail:
    found = q.report_with_company(session, report_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Report not found")
    report, company = found
    base = convert.report_out(report, company)
    markdown = html = None
    try:
        path = resolve_report_file(report.md_path)
    except OutsideReportsError:
        path = None
    if path is not None:
        markdown = path.read_text(encoding="utf-8", errors="replace")
        html = render_markdown(markdown)
    return ReportDetail(**base.model_dump(), markdown=markdown, html=html)


@router.get("/{report_id}/file/{fmt}")
def report_file(*, report_id: int, fmt: str, session: SessionDep) -> FileResponse:
    """Download the Markdown (``md``) or PDF (``pdf``) file of a report."""
    if fmt not in _MEDIA:
        raise HTTPException(status_code=404, detail="Format must be md or pdf")
    found = q.report_with_company(session, report_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Report not found")
    report, company = found
    raw = report.md_path if fmt == "md" else report.pdf_path
    try:
        path = resolve_report_file(raw)
    except OutsideReportsError as exc:
        raise HTTPException(status_code=403, detail="Report file is outside the reports folder") from exc
    if path is None:
        raise HTTPException(status_code=404, detail="Report file not found")
    key = company.isin if company is not None else report.kind
    return FileResponse(
        path,
        media_type=_MEDIA[fmt],
        filename=f"{key}_{report.as_of.isoformat()}.{fmt}",
        content_disposition_type="inline",
    )
