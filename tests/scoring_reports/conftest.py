"""Helpers for scoring / report tests: a small row factory for the test database (ISINs INE0SCOR....)."""

from __future__ import annotations

import itertools
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stockintel.core import models as m

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "scoring_reports"
AS_OF = date(2026, 12, 11)
_seq = itertools.count(1)


class Seed:
    """Creates rows in the (rolled-back) test session."""

    def __init__(self, session):
        self.s = session

    def company(self, n: int = 1, **kw: Any) -> m.Company:
        isin = kw.pop("isin", f"INE0SCOR{n:04d}")
        c = m.Company(isin=isin, name=kw.pop("name", f"Score Test {n} Ltd"), primary_symbol=kw.pop("symbol", f"SCOR{n}"),
                      primary_exchange="NSE", industry_basic=kw.pop("industry_basic", "Test Basic"),
                      industry=kw.pop("industry", "Test Industry"), industry_sector=kw.pop("industry_sector", "Test Sector"),
                      **kw)
        self.s.add(c)
        self.s.flush()
        return c

    def document(self, company: m.Company, doc_type: str = "annual_report", **kw: Any) -> m.Document:
        d = m.Document(company_id=company.id, doc_type=doc_type, source="test", sha256=f"scor{next(_seq):060d}",
                       source_url=kw.pop("source_url", f"https://example.test/doc{next(_seq)}.pdf"), **kw)
        self.s.add(d)
        self.s.flush()
        return d

    def announcement(self, company: m.Company, subject: str, when: date, body: str | None = None,
                     category: str | None = None, **kw: Any) -> m.Announcement:
        a = m.Announcement(company_id=company.id, exchange="NSE", exchange_ref=f"scor-{next(_seq)}",
                           subject=subject, body=body, category=category,
                           announced_at=datetime(when.year, when.month, when.day, 10, 0, tzinfo=UTC),
                           attachment_url=kw.pop("url", f"https://example.test/ann{next(_seq)}.pdf"), **kw)
        self.s.add(a)
        self.s.flush()
        return a

    def rating(self, company: m.Company, rating: str, when: date, action: str = "reaffirmed", **kw: Any) -> m.RatingAction:
        r = m.RatingAction(company_id=company.id, agency=kw.pop("agency", "CARE"), rating=rating, action=action,
                           action_date=when, source_ref=f"scor-rating-{next(_seq)}",
                           rationale_url=kw.pop("rationale_url", "https://example.test/rationale.pdf"), **kw)
        self.s.add(r)
        self.s.flush()
        return r

    def regulatory(self, company: m.Company, regulator: str, action_type: str, title: str, when: date,
                   match_status: str = "confirmed", **kw: Any) -> m.RegulatoryAction:
        r = m.RegulatoryAction(company_id=company.id, regulator=regulator, action_type=action_type, title=title,
                               order_date=when, match_status=match_status, source_ref=f"scor-reg-{next(_seq)}",
                               url=kw.pop("url", "https://example.test/order.pdf"), **kw)
        self.s.add(r)
        self.s.flush()
        return r

    def surveillance(self, company: m.Company, measure: str, as_of: date = AS_OF, **kw: Any) -> None:
        self.s.add(m.SurveillanceStatus(company_id=company.id, exchange="NSE", measure=measure, as_of=as_of, **kw))
        self.s.flush()

    def fact(self, company: m.Company, line_item: str, period_end: date, value: float, period_type: str = "FY",
             statement: str = "pl", basis: str = "standalone", dimension: str = "") -> None:
        self.s.add(m.FinancialFact(company_id=company.id, line_item=line_item, period_end=period_end,
                                   period_type=period_type, statement=statement, basis=basis, dimension=dimension,
                                   value=Decimal(str(value))))
        self.s.flush()

    def metric(self, company: m.Company, metric: str, value: float | None, period_end: date = date(2026, 9, 30),
               period_type: str = "TTM", **meta: Any) -> None:
        self.s.add(m.MetricValue(company_id=company.id, metric=metric, value=value, period_end=period_end,
                                 period_type=period_type, basis="consolidated", meta=meta))
        self.s.flush()

    def extracted(self, company: m.Company, module: str, key: str, value: dict, period_end: date | None = None,
                  page: int = 3, quote: str = "quoted text") -> m.ExtractedFact:
        doc = self.document(company)
        f = m.ExtractedFact(company_id=company.id, document_id=doc.id, module=module, key=key, value=value,
                            period_end=period_end, quote=quote, page=page, confidence=0.9, validated=True,
                            model="test", prompt_version="test-1")
        self.s.add(f)
        self.s.flush()
        return f

    def pledge(self, company: m.Company, as_of: date, pct: float) -> None:
        self.s.add(m.PledgeSnapshot(company_id=company.id, as_of=as_of, promoter_holding_pct=50.0,
                                    pledged_pct_of_promoter=pct, pledged_pct_of_total=pct / 2, source="test"))
        self.s.flush()

    def score(self, company: m.Company, pillar: str, value: float | None, as_of: date = AS_OF,
              components: dict | None = None) -> None:
        self.s.add(m.Score(company_id=company.id, pillar=pillar, value=value, as_of=as_of,
                           components=components or {}))
        self.s.flush()

    def flag(self, company: m.Company, rule_id: str, severity: str = "warning", status: str = "open",
             first_seen: datetime | None = None) -> m.Flag:
        f = m.Flag(company_id=company.id, rule_id=rule_id, severity=severity, title=rule_id, status=status,
                   evidence={"summary": f"{rule_id} test"},
                   first_seen=first_seen or datetime(2026, 12, 10, tzinfo=UTC))
        self.s.add(f)
        self.s.flush()
        return f


@pytest.fixture
def seed(db_session) -> Seed:
    return Seed(db_session)
