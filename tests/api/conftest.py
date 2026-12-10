"""Fixtures for the website API tests: a TestClient bound to the rolled-back ``db_session``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from stockintel.core import models as m

A, B, C = "INE0APIT0001", "INE0APIT0002", "INE0APIT0003"


@dataclass
class Seed:
    companies: dict[str, m.Company]
    reports: dict[str, m.Report]
    today: date


@pytest.fixture
def client(db_session, tmp_path):
    from fastapi.testclient import TestClient

    from stockintel.api.app import create_app
    from stockintel.api.deps import get_session

    app = create_app(static_dir=tmp_path / "no-dist")

    def _session():
        yield db_session

    app.dependency_overrides[get_session] = _session
    with TestClient(app) as c:
        yield c


def _dt(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, 6, 0, tzinfo=UTC)


@pytest.fixture
def seed(db_session) -> Seed:
    """Three companies (two in one industry) with one row or more in every table the API reads."""
    from stockintel.api.queries import today_local
    from stockintel.core.storage import Storage

    s = db_session
    today = today_local()
    cos = {}
    for isin, name, basic, size, watch in (
        (A, "APIT Alpha Ltd", "Auto Components & Equipments", "small", True),
        (B, "APIT Beta Ltd", "Auto Components & Equipments", "mid", False),
        (C, "APIT Gamma Ltd", "Pharmaceuticals", "small", False),
    ):
        c = m.Company(
            isin=isin,
            name=name,
            primary_exchange="NSE",
            primary_symbol=name.split()[1].upper(),
            industry_sector="Sector X",
            industry="Industry X",
            industry_basic=basic,
            size_category=size,
            tier="C" if watch else "A",
            is_watchlist=watch,
            in_pilot=isin != C,
            shares_outstanding=10_000_000,
        )
        c.listings = [m.Listing(exchange="NSE", symbol=c.primary_symbol)]
        s.add(c)
        cos[isin] = c
    s.flush()
    a, b, g = cos[A], cos[B], cos[C]

    for c, close in ((a, 100.0), (b, 200.0)):
        for k in range(5):
            s.add(
                m.PriceDaily(
                    company_id=c.id,
                    exchange="NSE",
                    trade_date=today - timedelta(days=5 - k),
                    close=close + k,
                    prev_close=close + k - 1,
                    volume=1000,
                )
            )
    for c, total, growth in ((a, 80.0, 70.0), (b, 60.0, 40.0), (g, 90.0, 85.0)):
        s.add(m.Score(company_id=c.id, as_of=today - timedelta(days=14), pillar="total", value=total - 10))
        s.add(m.Score(company_id=c.id, as_of=today - timedelta(days=7), pillar="total", value=total))
        s.add(
            m.Score(
                company_id=c.id,
                as_of=today - timedelta(days=7),
                pillar="growth",
                value=growth,
                components={"x": 1},
            )
        )
    for c, roe in ((a, 22.0), (b, 12.0), (g, 30.0)):
        s.add(
            m.MetricValue(
                company_id=c.id,
                period_end=date(2026, 3, 31),
                period_type="FY",
                basis="consolidated",
                metric="roe",
                value=roe,
            )
        )
    s.add(
        m.MetricValue(
            company_id=a.id,
            period_end=date(2025, 3, 31),
            period_type="FY",
            basis="consolidated",
            metric="roe",
            value=5.0,
        )
    )
    s.add(
        m.MetricValue(
            company_id=a.id,
            period_end=date(2026, 6, 30),
            period_type="Q",
            basis="consolidated",
            metric="ebitda_margin",
            value=15.0,
        )
    )

    for pe in (date(2026, 3, 31), date(2026, 6, 30)):
        for item, value in (("revenue_from_operations", 1_000_000_000), ("profit_after_tax", 100_000_000)):
            s.add(
                m.FinancialFact(
                    company_id=a.id, period_end=pe, period_type="Q", basis="consolidated", statement="pl",
                    line_item=item, value=Decimal(value),
                )
            )  # fmt: skip
    s.add(
        m.FinancialFact(
            company_id=a.id, period_end=date(2026, 3, 31), period_type="I", basis="standalone", statement="bs",
            line_item="total_assets", value=Decimal(5_000_000_000),
        )
    )  # fmt: skip
    s.add(
        m.Shareholding(
            company_id=a.id, period_end=date(2026, 6, 30), category="promoter", pct=55.0, pledged_pct=3.0
        )
    )
    s.add(
        m.PledgeSnapshot(
            company_id=a.id, as_of=date(2026, 6, 30), promoter_holding_pct=55.0, pledged_pct_of_promoter=3.0
        )
    )
    s.add(
        m.InsiderTrade(
            company_id=a.id, txn_type="buy", shares=100, disclosed_on=today, source_ref="apit-it-1"
        )
    )
    s.add(
        m.MarketDeal(
            company_id=a.id,
            deal_date=today,
            exchange="NSE",
            deal_type="bulk",
            side="buy",
            source_ref="apit-md-1",
        )
    )

    doc = m.Document(
        company_id=a.id, doc_type="transcript", source="nse", source_url="https://example.com/apit.pdf",
        title="APIT transcript", published_at=_dt(today - timedelta(days=30)), sha256="apit" + "0" * 60,
        parse_status="parsed",
    )  # fmt: skip
    s.add(doc)
    s.flush()
    s.add(
        m.Guidance(
            company_id=a.id, made_in_document_id=doc.id, metric="revenue_growth", target_text="Growth 15%",
            quote="We expect 15% growth", status="met",
        )
    )  # fmt: skip
    s.add(
        m.Guidance(
            company_id=a.id,
            made_in_document_id=doc.id,
            metric="capex",
            target_text="Capex",
            quote="q",
            status="missed",
        )
    )
    s.add(
        m.Guidance(
            company_id=a.id,
            made_in_document_id=doc.id,
            metric="plant",
            target_text="Plant",
            quote="q",
            status="pending",
        )
    )
    s.add(
        m.ExtractedFact(
            company_id=a.id, document_id=doc.id, module="management_tone", key="tone_score",
            value={"score": 0.4}, quote="confident", page=2, model="test", prompt_version="v1",
        )
    )  # fmt: skip
    s.add(
        m.ExtractedFact(
            company_id=a.id,
            document_id=doc.id,
            module="supply_chain",
            key="x",
            value={},
            model="t",
            prompt_version="v1",
        )
    )
    p1 = m.Person(name="Apit Person", normalized_name="apit person", din="99999901")
    s.add(p1)
    s.flush()
    s.add(m.CompanyRole(company_id=a.id, person_id=p1.id, role="md"))
    s.add(m.CompanyRole(company_id=b.id, person_id=p1.id, role="independent_director"))
    s.add(
        m.RegulatoryAction(
            company_id=a.id,
            person_id=p1.id,
            regulator="SEBI",
            action_type="order",
            title="APIT order",
            source_ref="apit-reg-1",
        )
    )
    s.add(m.SurveillanceStatus(company_id=a.id, exchange="NSE", measure="ASM_LT", as_of=today))
    s.add(
        m.RatingAction(
            company_id=a.id,
            agency="CRISIL",
            action="reaffirmed",
            rating="A",
            action_date=today,
            source_ref="apit-rt-1",
        )
    )
    s.add(
        m.Flag(
            company_id=g.id,
            rule_id="going_concern_doubt",
            severity="exclude",
            title="Going concern",
            first_seen=_dt(today),
        )
    )
    s.add(
        m.Flag(
            company_id=a.id,
            rule_id="promoter_pledge_high",
            severity="warning",
            title="Pledge high",
            first_seen=_dt(today - timedelta(days=1)),
        )
    )
    s.add(m.Flag(company_id=a.id, rule_id="old_rule", severity="warning", title="Old", status="closed"))
    s.add(
        m.Announcement(
            company_id=a.id, exchange="NSE", exchange_ref="apit-ann-1", subject="APIT results", announced_at=_dt(today),
            classified_type="results", document_id=doc.id,
        )
    )  # fmt: skip
    s.add(
        m.Announcement(
            company_id=b.id,
            exchange="BSE",
            exchange_ref="apit-ann-2",
            subject="APIT other",
            announced_at=_dt(today - timedelta(days=2)),
        )
    )
    s.add(
        m.ExpectedEvent(
            company_id=a.id,
            event_type="results",
            period_end=date(2026, 9, 30),
            due_date=today + timedelta(days=3),
            status="expected",
        )
    )
    s.add(
        m.ExpectedEvent(
            company_id=b.id,
            event_type="transcript",
            period_end=date(2026, 9, 30),
            due_date=today - timedelta(days=20),
            status="overdue",
        )
    )
    s.add(m.SourceHealth(source="apit_source", status="down", consecutive_failures=3, last_error="timeout"))

    # report files: one good, one outside the reports folder, one missing
    storage = Storage()
    paths = storage.report_paths(A, today)
    paths["md"].write_text(
        "# APIT report\n\n<script>alert(1)</script>\n\n| a | b |\n|---|---|\n| 1 | 2 |\n", encoding="utf-8"
    )
    paths["pdf"].write_bytes(b"%PDF-1.4\n%%EOF\n")
    secret = storage.root / "secret.md"
    secret.write_text("secret", encoding="utf-8")
    reports = {
        "good": m.Report(
            company_id=a.id,
            kind="company",
            as_of=today,
            md_path=str(paths["md"]),
            pdf_path=str(paths["pdf"]),
            score_total=80.0,
        ),
        "outside": m.Report(
            company_id=a.id,
            kind="company",
            as_of=today - timedelta(days=7),
            md_path="../secret.md",
            pdf_path=str(secret),
        ),
        "missing": m.Report(
            company_id=None, kind="weekly_digest", as_of=today, md_path="reports/_digest/none.md"
        ),
    }
    s.add_all(reports.values())
    s.flush()
    return Seed(companies=cos, reports=reports, today=today)


@pytest.fixture
def queue_table(db_session):
    """A minimal procrastinate_jobs table inside the test transaction (rolled back afterwards)."""
    db_session.execute(
        text(
            "CREATE TABLE procrastinate_jobs (id bigserial PRIMARY KEY, queue_name varchar(128) NOT NULL, "
            "task_name varchar(128) NOT NULL, status varchar(32) NOT NULL, attempts int DEFAULT 0, "
            "scheduled_at timestamptz)"
        )
    )
    rows = (
        [("llm", "t1", "todo")] * 3
        + [("llm", "t2", "doing")]
        + [("io", "t3", "failed")] * 2
        + [("io", "t4", "todo")]
    )
    for q, t, st in rows:
        db_session.execute(
            text("INSERT INTO procrastinate_jobs (queue_name, task_name, status) VALUES (:q, :t, :s)"),
            {"q": q, "t": t, "s": st},
        )
