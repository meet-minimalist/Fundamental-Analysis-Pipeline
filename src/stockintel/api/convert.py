"""Convert database rows into API response models."""

from __future__ import annotations

from stockintel.api import schemas as s
from stockintel.api.files import report_file_exists
from stockintel.api.queries import CompanyRowData
from stockintel.core import models as m


def brief(company: m.Company | None) -> s.CompanyBrief | None:
    return s.CompanyBrief.model_validate(company) if company is not None else None


def flag_counts(counts: dict[str, int]) -> s.FlagCounts:
    total = counts.get("total")
    if total is None:
        total = sum(v for k, v in counts.items() if k in ("exclude", "warning", "info"))
    return s.FlagCounts(
        exclude=counts.get("exclude", 0),
        warning=counts.get("warning", 0),
        info=counts.get("info", 0),
        total=total,
    )


def screen_row(row: CompanyRowData, *, is_self: bool = False) -> s.ScreenRow:
    base = s.CompanyBrief.model_validate(row.company).model_dump()
    return s.ScreenRow(
        **base,
        total_score=row.total_score,
        score_as_of=row.score_as_of,
        scores=row.scores,
        price=row.price,
        price_date=row.price_date,
        change_pct=row.change_pct,
        market_cap=row.market_cap,
        flags=flag_counts(row.flags),
        metrics=row.metrics,
        is_self=is_self,
    )


def report_out(report: m.Report, company: m.Company | None) -> s.ReportOut:
    return s.ReportOut(
        id=report.id,
        kind=report.kind,
        as_of=report.as_of,
        score_total=report.score_total,
        summary=report.summary,
        has_md=report_file_exists(report.md_path),
        has_pdf=report_file_exists(report.pdf_path),
        created_at=report.created_at,
        company=brief(company),
    )


def flag_out(flag: m.Flag, company: m.Company | None = None) -> s.FlagOut:
    out = s.FlagOut.model_validate(flag)
    out.company = brief(company)
    return out


def calendar_item(event: m.ExpectedEvent, company: m.Company) -> s.CalendarItem:
    return s.CalendarItem(
        id=event.id,
        company=s.CompanyBrief.model_validate(company),
        event_type=event.event_type,
        period_end=event.period_end,
        due_date=event.due_date,
        scheduled_date=event.scheduled_date,
        received_at=event.received_at,
        status=event.status,
        notes=event.notes,
        effective_date=event.scheduled_date or event.due_date,
        document_id=event.document_id,
    )


def doc_ref(doc: m.Document | None) -> s.DocRef | None:
    return s.DocRef.model_validate(doc) if doc is not None else None
