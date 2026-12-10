"""Fake demo data for website development. NOT real data.

Fills a SEPARATE database ``stockintel_demo`` on the same PostgreSQL server (never the main
``stockintel`` database) with clearly fake companies ("DEMO ..." names, ISINs ``INE0DEMO0001``...).
Report files go to ``<demo data root>/reports`` (default ``data/demo``).

Run::

    .venv/Scripts/python -m stockintel.api.demo_seed            # or: stockintel web demo-seed

See ``src/stockintel/api/README.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.orm import Session

from stockintel.core import models as m
from stockintel.core.config import REPO_ROOT, load_yaml
from stockintel.core.logging import get_logger

log = get_logger(__name__)

DEMO_DB = "stockintel_demo"
DEMO_DATA_ROOT = REPO_ROOT / "data" / "demo"
CR = 10_000_000  # one crore in rupees
DISCLAIMER = "Personal research tool. Not investment advice."


# --------------------------------------------------------------------------- connection


def demo_url(base: str | None = None) -> URL:
    """URL of the demo database on the same server as ``base`` (default: the configured database)."""
    if base is None:
        from stockintel.core.db import database_url

        base = database_url()
    return make_url(base).set(database=DEMO_DB)


def _check_demo(url: URL) -> None:
    if url.database != DEMO_DB:
        raise RuntimeError(f"Refusing to write demo data into database {url.database!r}; only {DEMO_DB!r}.")


def ensure_demo_database(url: URL) -> Engine:
    """Create the demo database, extensions, tables and job-queue tables when missing."""
    _check_demo(url)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        found = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": DEMO_DB}).scalar()
        if not found:
            conn.execute(text(f'CREATE DATABASE "{DEMO_DB}"'))
            log.info("Created database %s", DEMO_DB)
    admin.dispose()
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    m.Base.metadata.create_all(engine)
    with engine.connect() as conn:
        missing = conn.execute(text("SELECT to_regclass('public.procrastinate_jobs')")).scalar() is None
    if missing:  # the real job-queue schema, so the pipeline page shows real-looking counts
        import psycopg
        from procrastinate.schema import SchemaManager

        libpq = url.set(drivername="postgresql").render_as_string(hide_password=False)
        with psycopg.connect(libpq, autocommit=True) as raw:
            raw.execute(SchemaManager.get_schema())
    return engine


def reset(engine: Engine) -> None:
    _check_demo(engine.url)
    names = ", ".join(f'"{t.name}"' for t in m.Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
        conn.execute(text("TRUNCATE procrastinate_jobs RESTART IDENTITY CASCADE"))


# --------------------------------------------------------------------------- fake universe


@dataclass
class DemoCo:
    name: str
    symbol: str
    macro: str
    sector: str
    industry: str
    basic: str
    size: str
    template: str = "corporate"
    revenue_q_cr: float = 200.0  # latest quarterly revenue, crore
    margin: float = 0.15  # EBITDA margin
    growth: float = 0.12  # yearly revenue growth
    price: float = 500.0
    shares_cr: float = 5.0  # shares outstanding, crore


AUTO = (
    "Consumer Discretionary",
    "Automobile and Auto Components",
    "Auto Components",
    "Auto Components & Equipments",
)
PHARMA = ("Healthcare", "Healthcare", "Pharmaceuticals & Biotechnology", "Pharmaceuticals")
HFC = ("Financial Services", "Financial Services", "Finance", "Housing Finance Company")
IT = (
    "Information Technology",
    "Information Technology",
    "IT - Software",
    "Computers - Software & Consulting",
)
CAPG = ("Industrials", "Capital Goods", "Electrical Equipment", "Heavy Electrical Equipment")

COMPANIES = [
    DemoCo(
        "DEMO Axle Works Ltd",
        "DEMOAXLE",
        *AUTO,
        "small",
        revenue_q_cr=420,
        margin=0.16,
        growth=0.14,
        price=812,
    ),
    DemoCo(
        "DEMO Brake Systems Ltd",
        "DEMOBRAKE",
        *AUTO,
        "small",
        revenue_q_cr=260,
        margin=0.11,
        growth=0.06,
        price=233,
    ),
    DemoCo(
        "DEMO Gear Forge Ltd",
        "DEMOGEAR",
        *AUTO,
        "micro",
        revenue_q_cr=95,
        margin=0.19,
        growth=0.22,
        price=145,
    ),
    DemoCo(
        "DEMO Piston Parts Ltd",
        "DEMOPISTON",
        *AUTO,
        "mid",
        revenue_q_cr=1150,
        margin=0.13,
        growth=0.09,
        price=1620,
    ),
    DemoCo(
        "DEMO Pharma Labs Ltd",
        "DEMOPHARMA",
        *PHARMA,
        "small",
        revenue_q_cr=610,
        margin=0.23,
        growth=0.11,
        price=990,
    ),
    DemoCo(
        "DEMO Generic Cures Ltd",
        "DEMOCURE",
        *PHARMA,
        "micro",
        revenue_q_cr=120,
        margin=0.08,
        growth=-0.03,
        price=58,
    ),
    DemoCo(
        "DEMO API Chem Ltd",
        "DEMOAPI",
        *PHARMA,
        "small",
        revenue_q_cr=340,
        margin=0.27,
        growth=0.18,
        price=1275,
    ),
    DemoCo(
        "DEMO Home Finance Ltd",
        "DEMOHOME",
        *HFC,
        "small",
        "nbfc",
        revenue_q_cr=480,
        margin=0.62,
        growth=0.2,
        price=455,
    ),
    DemoCo(
        "DEMO Griha Credit Ltd",
        "DEMOGRIHA",
        *HFC,
        "micro",
        "nbfc",
        revenue_q_cr=70,
        margin=0.4,
        growth=-0.12,
        price=21,
    ),
    DemoCo(
        "DEMO Code Systems Ltd",
        "DEMOCODE",
        *IT,
        "small",
        revenue_q_cr=780,
        margin=0.21,
        growth=0.1,
        price=1430,
    ),
    DemoCo(
        "DEMO Cloud Infotech Ltd",
        "DEMOCLOUD",
        *IT,
        "micro",
        revenue_q_cr=60,
        margin=0.17,
        growth=0.31,
        price=310,
    ),
    DemoCo(
        "DEMO Power Equipment Ltd",
        "DEMOPOWER",
        *CAPG,
        "mid",
        revenue_q_cr=1500,
        margin=0.12,
        growth=0.25,
        price=2750,
    ),
]

PILOT = {0, 1, 2, 4, 5, 7, 8, 9}
WATCHLIST = {0, 4}
PERSON_NAMES = [
    "Asha Demo", "Ravi Demo", "Meera Demo", "Karan Demo", "Leela Demo", "Vikram Demo", "Nisha Demo",
    "Arjun Demo", "Pooja Demo", "Sanjay Demo", "Divya Demo", "Rohit Demo", "Kavita Demo", "Imran Demo",
]  # fmt: skip


def isin_of(i: int) -> str:
    return f"INE0DEMO{i + 1:04d}"


# --------------------------------------------------------------------------- dates


def quarter_ends(last: date, n: int) -> list[date]:
    """``n`` quarter-end dates up to ``last`` (inclusive), oldest first."""
    ends = []
    y, mth = last.year, last.month
    for _ in range(n):
        d = date(y, mth, 31 if mth in (3, 12) else 30)
        ends.append(d)
        mth -= 3
        if mth <= 0:
            mth += 12
            y -= 1
    return sorted(ends)


def next_quarter_end(d: date) -> date:
    y, mth = (d.year, d.month + 3) if d.month < 12 else (d.year + 1, 3)
    return date(y, mth, 31 if mth in (3, 12) else 30)


def last_quarter_end(today: date) -> date:
    candidates = [date(today.year, mth, 31 if mth in (3, 12) else 30) for mth in (3, 6, 9, 12)]
    past = [d for d in candidates if d <= today - timedelta(days=45)]
    return past[-1] if past else date(today.year - 1, 12, 31)


def trading_days(end: date, n: int) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def _dt(d: date, hour: int = 10, minute: int = 0) -> datetime:
    # IST 10:00 = UTC 04:30
    return datetime.combine(d, time(hour, minute), tzinfo=UTC) - timedelta(hours=5, minutes=30)


def _sha(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


# --------------------------------------------------------------------------- files


def tiny_pdf(lines: list[str]) -> bytes:
    """A small valid one-page PDF with the given text lines (Helvetica)."""

    def esc(s: str) -> str:
        return (
            s.replace("\\", "\\\\")
            .replace("(", "\\(")
            .replace(")", "\\)")
            .encode("latin-1", "replace")
            .decode("latin-1")
        )

    body = "BT /F1 11 Tf 50 800 Td 15 TL " + " ".join(f"({esc(line)}) '" for line in lines) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(body)} >>\nstream\n{body}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


# --------------------------------------------------------------------------- seeding


class Seeder:
    def __init__(self, session: Session, data_root: Path, today: date, seed: int = 7):
        self.s = session
        self.data_root = data_root
        self.today = today
        self.rnd = random.Random(seed)
        self.companies: list[m.Company] = []
        self.docs: dict[int, list[m.Document]] = {}
        self.total_score: dict[int, float] = {}
        self.lq = last_quarter_end(today)
        self.last_price: dict[int, float] = {}

    def _insert(self, model: type[m.Base], rows: list[dict[str, Any]]) -> None:
        """Bulk insert; every row gets the same keys (missing ones are None)."""
        if not rows:
            return
        keys = list(dict.fromkeys(k for r in rows for k in r))
        self.s.execute(model.__table__.insert(), [{k: r.get(k) for k in keys} for r in rows])

    def price(self, i: int) -> float:
        return self.last_price.get(i, COMPANIES[i].price)

    # .................................................................. companies
    def companies_and_listings(self) -> None:
        for i, d in enumerate(COMPANIES):
            c = m.Company(
                isin=isin_of(i),
                name=d.name,
                cin=f"L99999MH2000PLC{900000 + i:06d}",
                primary_exchange="NSE",
                primary_symbol=d.symbol,
                industry_macro=d.macro,
                industry_sector=d.sector,
                industry=d.industry,
                industry_basic=d.basic,
                size_category=d.size,
                accounting_template=d.template,
                tier="C" if i in PILOT else ("B" if i % 2 else "A"),
                is_watchlist=i in WATCHLIST,
                in_pilot=i in PILOT,
                face_value=Decimal("2") if i % 3 else Decimal("10"),
                shares_outstanding=int(d.shares_cr * CR),
                meta={"demo": True},
            )
            c.listings = [
                m.Listing(
                    exchange="NSE", symbol=d.symbol, series_or_group="EQ", listed_on=date(2005 + i, 4, 1)
                ),
                m.Listing(exchange="BSE", symbol=str(990001 + i), series_or_group="B" if i % 2 else "A"),
            ]
            self.s.add(c)
            self.companies.append(c)
        self.s.flush()

    # .................................................................. prices
    def prices(self) -> None:
        days = trading_days(self.today - timedelta(days=1), 520)
        rows = []
        for i, c in enumerate(self.companies):
            d = COMPANIES[i]
            price = d.price / math.exp(0.0004 * len(days) * (1 + d.growth))
            prev = price
            for day in days:
                drift = 0.0004 * (1 + d.growth)
                price = max(1.0, price * math.exp(drift + self.rnd.gauss(0, 0.018)))
                vol = int(self.rnd.uniform(0.2, 1.5) * 1e6 / max(price / 100, 0.5))
                rows.append(
                    {
                        "company_id": c.id,
                        "exchange": "NSE",
                        "trade_date": day,
                        "open": round(prev * (1 + self.rnd.gauss(0, 0.004)), 2),
                        "high": round(max(prev, price) * (1 + abs(self.rnd.gauss(0, 0.008))), 2),
                        "low": round(min(prev, price) * (1 - abs(self.rnd.gauss(0, 0.008))), 2),
                        "close": round(price, 2),
                        "prev_close": round(prev, 2),
                        "volume": vol,
                        "traded_value": round(vol * price, 2),
                        "trades": vol // 120,
                        "delivery_qty": int(vol * self.rnd.uniform(0.3, 0.7)),
                    }
                )
                prev = price
            self.last_price[i] = round(price, 2)
        self._insert(m.PriceDaily, rows)

    # .................................................................. financials
    def financials(self) -> None:
        qs = quarter_ends(self.lq, 12)
        fys = [d for d in quarter_ends(self.lq, 24) if d.month == 3][-5:]
        rows: list[dict[str, Any]] = []
        metric_rows: list[dict[str, Any]] = []
        for i, c in enumerate(self.companies):
            d = COMPANIES[i]
            bases = ["consolidated", "standalone"] if i % 3 != 2 else ["standalone"]
            q_rev: dict[date, float] = {}
            for k, pe in enumerate(qs):
                years_back = (len(qs) - 1 - k) / 4
                seasonal = 1 + 0.05 * math.sin(k * 1.6)
                q_rev[pe] = (
                    d.revenue_q_cr
                    * CR
                    / ((1 + d.growth) ** years_back)
                    * seasonal
                    * self.rnd.uniform(0.95, 1.05)
                )
            for basis in bases:
                scale = 1.0 if basis == "consolidated" else 0.86
                # quarterly P&L
                for pe in qs:
                    pl = self._pl(q_rev[pe] * scale, d)
                    for item, value in pl.items():
                        rows.append(
                            self._fact(c.id, pe, "Q", basis, "pl", item, value, pe - timedelta(days=91))
                        )
                    if basis == bases[0]:
                        for seg, share in (("Domestic", 0.68), ("Exports", 0.32)):
                            rows.append(
                                self._fact(
                                    c.id,
                                    pe,
                                    "Q",
                                    basis,
                                    "segment",
                                    "segment_revenue",
                                    pl["revenue_from_operations"] * share,
                                    None,
                                    seg,
                                )
                            )
                            rows.append(
                                self._fact(
                                    c.id,
                                    pe,
                                    "Q",
                                    basis,
                                    "segment",
                                    "segment_result",
                                    pl["ebitda"] * share * 0.8,
                                    None,
                                    seg,
                                )
                            )
                # yearly P&L, balance sheet, cash flow
                for fy in fys:
                    rev = (
                        sum(q_rev.get(qe, q_rev[qs[0]] / (1 + d.growth)) for qe in quarter_ends(fy, 4))
                        * scale
                    )
                    if fy < qs[0]:
                        rev = q_rev[qs[0]] * 4 * scale / ((1 + d.growth) ** ((qs[0] - fy).days / 365 + 0.5))
                    pl = self._pl(rev, d)
                    for item, value in pl.items():
                        rows.append(
                            self._fact(c.id, fy, "FY", basis, "pl", item, value, date(fy.year - 1, 4, 1))
                        )
                    equity = rev * self.rnd.uniform(0.5, 0.9)
                    debt = equity * (0.15 + 0.7 * self.rnd.random() if d.template == "corporate" else 5.5)
                    bs = {
                        "total_assets": equity + debt + rev * 0.3,
                        "total_equity": equity,
                        "borrowings": debt,
                        "cash_and_equivalents": rev * self.rnd.uniform(0.02, 0.12),
                        "trade_receivables": rev * self.rnd.uniform(0.12, 0.28),
                        "inventories": rev * self.rnd.uniform(0.08, 0.2)
                        if d.template == "corporate"
                        else 0.0,
                        "property_plant_equipment": rev * self.rnd.uniform(0.2, 0.6),
                    }
                    for item, value in bs.items():
                        rows.append(self._fact(c.id, fy, "I", basis, "bs", item, value, None))
                    cfo = pl["ebitda"] * self.rnd.uniform(0.45 if i == 1 else 0.7, 1.0)
                    capex = -rev * self.rnd.uniform(0.03, 0.1)
                    cf = {
                        "cash_from_operations": cfo,
                        "capex": capex,
                        "cash_from_investing": capex * 1.1,
                        "cash_from_financing": -cfo * 0.3,
                        "free_cash_flow": cfo + capex,
                    }
                    for item, value in cf.items():
                        rows.append(
                            self._fact(c.id, fy, "FY", basis, "cf", item, value, date(fy.year - 1, 4, 1))
                        )
                    if basis == bases[0]:
                        metric_rows += self._fy_metrics(c.id, fy, basis, pl, bs, cfo)
                if basis == bases[0]:
                    for pe in qs:
                        pl = self._pl(q_rev[pe] * scale, d)
                        for name, value in (
                            ("ebitda_margin", pl["ebitda"] / pl["revenue_from_operations"] * 100),
                            ("pat_margin", pl["net_profit"] / pl["revenue_from_operations"] * 100),
                        ):
                            metric_rows.append(self._metric(c.id, pe, "Q", basis, name, value))
                    ttm_rev = sum(q_rev[x] for x in qs[-4:]) * scale
                    prev_rev = sum(q_rev[x] for x in qs[-8:-4]) * scale
                    ttm = self._pl(ttm_rev, d)
                    metric_rows += [
                        self._metric(
                            c.id, self.lq, "TTM", basis, "revenue_yoy_ttm", (ttm_rev / prev_rev - 1) * 100
                        ),
                        self._metric(
                            c.id, self.lq, "TTM", basis, "ebitda_margin_ttm", ttm["ebitda"] / ttm_rev * 100
                        ),
                        self._metric(
                            c.id, self.lq, "TTM", basis, "pat_margin_ttm", ttm["net_profit"] / ttm_rev * 100
                        ),
                        self._metric(
                            c.id, self.lq, "TTM", basis, "eps_ttm", ttm["net_profit"] / (d.shares_cr * CR)
                        ),
                    ]
                    metric_rows += self._valuation(c, d, ttm, basis)
        self._insert(m.FinancialFact, rows)
        self._percentiles(metric_rows)
        self._insert(m.MetricValue, metric_rows)

    def _pl(self, revenue: float, d: DemoCo) -> dict[str, float]:
        other = revenue * 0.015
        ebitda = revenue * d.margin * self.rnd.uniform(0.92, 1.08)
        dep = revenue * 0.035
        fin = revenue * (0.02 if d.template == "corporate" else 0.35)
        pbt = ebitda + other - dep - fin
        tax = max(pbt, 0) * 0.252
        return {
            "revenue_from_operations": revenue,
            "other_income": other,
            "total_income": revenue + other,
            "total_expenses": revenue - ebitda + dep + fin,
            "ebitda": ebitda,
            "depreciation": dep,
            "finance_costs": fin,
            "profit_before_tax": pbt,
            "tax_expense": tax,
            "net_profit": pbt - tax,
        }

    def _fact(self, cid, pe, pt, basis, stmt, item, value, start, dim="") -> dict[str, Any]:
        return {
            "company_id": cid,
            "period_start": start,
            "period_end": pe,
            "period_type": pt,
            "basis": basis,
            "statement": stmt,
            "line_item": item,
            "dimension": dim,
            "value": Decimal(str(round(value, 2))),
            "unit": "INR",
            "source_concept": f"demo:{item}",
            "is_audited": pt == "FY",
        }

    def _metric(self, cid, pe, pt, basis, metric, value, pct=None) -> dict[str, Any]:
        return {
            "company_id": cid,
            "period_end": pe,
            "period_type": pt,
            "basis": basis,
            "metric": metric,
            "value": None if value is None else round(float(value), 4),
            "peer_percentile": pct,
            "meta": {"demo": True},
        }

    def _fy_metrics(self, cid, fy, basis, pl, bs, cfo) -> list[dict[str, Any]]:
        rev = pl["revenue_from_operations"]
        capital = bs["total_equity"] + bs["borrowings"]
        return [
            self._metric(cid, fy, "FY", basis, "roe", pl["net_profit"] / bs["total_equity"] * 100),
            self._metric(
                cid, fy, "FY", basis, "roce", (pl["profit_before_tax"] + pl["finance_costs"]) / capital * 100
            ),
            self._metric(cid, fy, "FY", basis, "ebitda_margin", pl["ebitda"] / rev * 100),
            self._metric(cid, fy, "FY", basis, "pat_margin", pl["net_profit"] / rev * 100),
            self._metric(cid, fy, "FY", basis, "debt_to_equity", bs["borrowings"] / bs["total_equity"]),
            self._metric(
                cid, fy, "FY", basis, "interest_coverage", pl["ebitda"] / max(pl["finance_costs"], 1)
            ),
            self._metric(cid, fy, "FY", basis, "receivable_days", bs["trade_receivables"] / rev * 365),
            self._metric(cid, fy, "FY", basis, "cfo_to_ebitda", cfo / pl["ebitda"]),
        ]

    def _valuation(self, c: m.Company, d: DemoCo, ttm: dict[str, float], basis: str) -> list[dict[str, Any]]:
        day = self.today - timedelta(days=1)
        mcap = self.price(COMPANIES.index(d)) * d.shares_cr * CR
        r = self.rnd
        vals = {
            "market_cap": mcap,
            "pe": mcap / ttm["net_profit"] if ttm["net_profit"] > 0 else None,
            "pb": r.uniform(1.2, 9),
            "ev_ebitda": r.uniform(6, 30),
            "dividend_yield": r.uniform(0, 2.5),
            "fcf_yield": r.uniform(-2, 6),
            "roce_3y_avg": r.uniform(8, 32),
            "margin_stability_5y": r.uniform(40, 95),
            "revenue_cagr_3y": d.growth * 100 + r.uniform(-3, 3),
            "pat_cagr_3y": d.growth * 120 + r.uniform(-6, 6),
            "cfo_to_ebitda_3y": r.uniform(0.4, 1.0),
            "piotroski_f": float(r.randint(2, 9)),
            "altman_z": r.uniform(0.8, 6),
            "beneish_m": r.uniform(-3.2, -1.2),
            "promoter_holding": r.uniform(35, 72),
            "pledge_pct": r.choice([0, 0, 0, 4.5, 12.0, 34.2]),
        }
        return [self._metric(c.id, day, "D", basis, k, v) for k, v in vals.items()]

    @staticmethod
    def _percentiles(rows: list[dict[str, Any]]) -> None:
        groups: dict[tuple, list[dict[str, Any]]] = {}
        for r in rows:
            groups.setdefault((r["metric"], r["period_end"], r["period_type"]), []).append(r)
        for group in groups.values():
            vals = sorted(r["value"] for r in group if r["value"] is not None)
            for r in group:
                if r["value"] is None or len(vals) < 2:
                    continue
                r["peer_percentile"] = round(vals.index(r["value"]) / (len(vals) - 1) * 100, 1)

    # .................................................................. scores
    def scores(self) -> None:
        pillars = load_yaml("scoring").get("pillars") or {}
        rows = []
        sundays = [self.today - timedelta(days=(self.today.weekday() + 1) % 7 + 7 * k) for k in range(8)]
        for i, c in enumerate(self.companies):
            base = {p: self.rnd.uniform(30, 90) for p in pillars}
            if i == 8:  # the distressed one
                base = {p: self.rnd.uniform(10, 40) for p in pillars}
            for k, as_of in enumerate(sorted(sundays)):
                total = 0.0
                for p, spec in pillars.items():
                    v = max(0.0, min(100.0, base[p] + self.rnd.gauss(0, 2) + k * 0.3))
                    comps = {
                        name: {"percentile": round(self.rnd.uniform(5, 95), 1), "weight": cs.get("weight")}
                        for name, cs in (spec.get("components") or {}).items()
                    }
                    rows.append(
                        {
                            "company_id": c.id,
                            "as_of": as_of,
                            "pillar": p,
                            "value": round(v, 1),
                            "components": comps,
                        }
                    )
                    total += v * float(spec.get("weight", 0))
                rows.append(
                    {
                        "company_id": c.id,
                        "as_of": as_of,
                        "pillar": "total",
                        "value": round(total, 1),
                        "components": {"method": "weighted pillar average (demo)"},
                    }
                )
                self.total_score[c.id] = round(total, 1)
        self._insert(m.Score, rows)

    # .................................................................. ownership
    def ownership(self) -> None:
        qs = quarter_ends(self.lq, 8)
        sh, pl, trades, deals = [], [], [], []
        for i, c in enumerate(self.companies):
            promoter = self.rnd.uniform(40, 72)
            fii, dii, mf = self.rnd.uniform(2, 15), self.rnd.uniform(2, 10), self.rnd.uniform(1, 12)
            pledge = 34.2 if i == 1 else (12.0 if i == 8 else 0.0)
            for k, pe in enumerate(qs):
                promoter_k = promoter - (0.4 * k if i == 8 else -0.1 * k)
                fii_k = fii + self.rnd.gauss(0, 0.6)
                dii_k = dii + self.rnd.gauss(0, 0.4)
                mf_k = mf + 0.2 * k
                public = 100 - promoter_k - fii_k - dii_k - mf_k
                pledge_k = pledge + (k * 1.5 if i == 1 else 0)
                for cat, pct, pl_pct in (
                    ("promoter", promoter_k, pledge_k),
                    ("fii", fii_k, None),
                    ("dii", dii_k, None),
                    ("mutual_funds", mf_k, None),
                    ("public", public, None),
                ):
                    sh.append(
                        {
                            "company_id": c.id,
                            "period_end": pe,
                            "category": cat,
                            "pct": round(pct, 2),
                            "shares": int(pct / 100 * c.shares_outstanding),
                            "holders": int(self.rnd.uniform(5_000, 90_000)) if cat == "public" else None,
                            "pledged_pct": round(pl_pct, 2) if pl_pct is not None else None,
                        }
                    )
                pl.append(
                    {
                        "company_id": c.id,
                        "as_of": pe,
                        "promoter_holding_pct": round(promoter_k, 2),
                        "pledged_pct_of_promoter": round(pledge_k, 2),
                        "pledged_pct_of_total": round(pledge_k * promoter_k / 100, 2),
                        "source": "demo",
                    }
                )
            for t in range(3):
                day = self.today - timedelta(days=12 + 40 * t + i)
                trades.append(
                    {
                        "company_id": c.id,
                        "person_name": PERSON_NAMES[(i + t) % len(PERSON_NAMES)],
                        "person_category": "Promoter" if t == 0 else "Director",
                        "txn_type": "sell" if (i + t) % 3 == 0 else "buy",
                        "security_type": "Equity Shares",
                        "shares": 10_000 * (t + 1),
                        "value": Decimal(str(round(10_000 * (t + 1) * self.price(i), 2))),
                        "txn_date_from": day - timedelta(days=2),
                        "txn_date_to": day - timedelta(days=1),
                        "disclosed_on": day,
                        "mode": "Market Purchase" if (i + t) % 3 else "Market Sale",
                        "exchange": "NSE",
                        "source_ref": f"demo-insider-{c.isin}-{t}",
                    }
                )
            if i % 2 == 0:
                deals.append(
                    {
                        "company_id": c.id,
                        "deal_date": self.today - timedelta(days=9 + i),
                        "exchange": "NSE",
                        "deal_type": "bulk" if i % 4 else "block",
                        "client_name": "DEMO Capital Fund",
                        "side": "buy",
                        "quantity": 250_000,
                        "price": self.price(i),
                        "source_ref": f"demo-deal-{c.isin}",
                    }
                )
        self._insert(m.Shareholding, sh)
        self._insert(m.PledgeSnapshot, pl)
        self._insert(m.InsiderTrade, trades)
        self._insert(m.MarketDeal, deals)

    # .................................................................. documents and announcements
    def documents(self) -> None:
        fys = [d for d in quarter_ends(self.lq, 12) if d.month == 3][-2:]
        qs = quarter_ends(self.lq, 4)
        statuses = ["parsed", "parsed", "parsed", "pending", "ocr_needed", "failed"]
        for i, c in enumerate(self.companies):
            docs: list[m.Document] = []
            specs: list[tuple[str, str, date, str, int]] = []
            for fy in fys:
                specs.append(("annual_report", f"Annual Report FY{fy.year}", fy, "FY", fy.toordinal() + 140))
            for qe in qs:
                specs.append(
                    (
                        "results",
                        f"Financial results for quarter ended {qe:%d %b %Y}",
                        qe,
                        "Q",
                        qe.toordinal() + 40,
                    )
                )
                specs.append(("results_xbrl", f"XBRL results {qe:%b %Y}", qe, "Q", qe.toordinal() + 40))
                specs.append(
                    (
                        "transcript",
                        f"Earnings call transcript Q ended {qe:%b %Y}",
                        qe,
                        "Q",
                        qe.toordinal() + 48,
                    )
                )
            specs.append(
                (
                    "presentation",
                    f"Investor presentation {qs[-1]:%b %Y}",
                    qs[-1],
                    "Q",
                    qs[-1].toordinal() + 41,
                )
            )
            specs.append(
                ("rating_rationale", "Rating rationale (DEMO CRA)", qs[-2], "Q", qs[-2].toordinal() + 20)
            )
            specs.append(
                (
                    "shareholding_xbrl",
                    f"Shareholding pattern {qs[-1]:%b %Y}",
                    qs[-1],
                    "Q",
                    qs[-1].toordinal() + 18,
                )
            )
            for k, (dtype, title, pe, pt, ordinal) in enumerate(specs):
                published = date.fromordinal(min(ordinal, (self.today - timedelta(days=1)).toordinal()))
                status = statuses[(i + k) % len(statuses)] if dtype != "results_xbrl" else "parsed"
                doc = m.Document(
                    company_id=c.id,
                    doc_type=dtype,
                    source="nse" if k % 3 else "bse",
                    source_url=f"https://example.com/demo/{c.isin}/{dtype}-{pe.isoformat()}.pdf",
                    title=f"{c.name}: {title}",
                    published_at=_dt(published, 17, 30),
                    period_end=pe,
                    period_type=pt,
                    sha256=_sha(c.isin, dtype, pe, k),
                    mime="application/pdf" if dtype != "results_xbrl" else "application/xml",
                    size_bytes=int(self.rnd.uniform(0.2, 9) * 1e6),
                    pages=self.rnd.randint(8, 260) if dtype != "results_xbrl" else None,
                    parse_status=status,
                    parser="pymupdf" if status == "parsed" else None,
                    is_scanned=status == "ocr_needed",
                    meta={"demo": True},
                )
                self.s.add(doc)
                docs.append(doc)
            self.docs[c.id] = docs
        self.s.flush()

        subjects = [
            ("results", "Financial Results", "Outcome of Board Meeting - financial results for the quarter"),
            ("transcript", "Analysts/Institutional Investor Meet", "Transcript of earnings conference call"),
            ("presentation", "Investor Presentation", "Investor presentation for the quarter"),
            ("reg30_event", "Award of Order", "Receipt of order worth Rs 120 crore from a DEMO customer"),
            ("board_meeting", "Board Meeting Intimation", "Intimation of board meeting to consider results"),
            ("rating_rationale", "Credit Rating", "Credit rating reaffirmed by DEMO CRA"),
            ("reg30_event", "Change in Directors/KMP", "Resignation of independent director"),
            (None, "General Updates", "Clarification sought by the exchange on price movement"),
            ("agm_notice", "AGM", "Notice of the annual general meeting"),
        ]
        rows = []
        for i, c in enumerate(self.companies):
            docs_by_type = {}
            for doc in self.docs[c.id]:
                docs_by_type.setdefault(doc.doc_type, doc)
            for k in range(10):
                ctype, cat, subj = subjects[(i + k) % len(subjects)]
                when = _dt(self.today - timedelta(days=k * 6 + i % 5), 9 + k % 9, (7 * k) % 60)
                doc = docs_by_type.get(ctype) if ctype and k % 2 == 0 else None
                rows.append(
                    {
                        "company_id": c.id,
                        "exchange": "NSE" if k % 3 else "BSE",
                        "exchange_ref": f"DEMO-{c.isin}-{k}",
                        "symbol": c.primary_symbol,
                        "isin": c.isin,
                        "category": cat,
                        "subject": f"{c.name}: {subj}",
                        "announced_at": when,
                        "attachment_url": f"https://example.com/demo/{c.isin}/announcement-{k}.pdf",
                        "classified_type": ctype,
                        "document_id": doc.id if doc else None,
                        "processed": doc is not None,
                        "raw": {"demo": True},
                    }
                )
        self._insert(m.Announcement, rows)

    # .................................................................. calendar
    def calendar(self) -> None:
        t = self.today
        next_q = next_quarter_end(self.lq)
        rows = []
        for i, c in enumerate(self.companies):
            rows.append(
                {
                    "company_id": c.id,
                    "event_type": "results",
                    "period_end": self.lq,
                    "due_date": self.lq + timedelta(days=45),
                    "scheduled_date": self.lq + timedelta(days=38 + i % 6),
                    "received_at": _dt(self.lq + timedelta(days=38 + i % 6), 18),
                    "status": "processed" if i % 4 else "received",
                }
            )
            rows.append(
                {
                    "company_id": c.id,
                    "event_type": "results",
                    "period_end": next_q,
                    "due_date": next_q + timedelta(days=45 if next_q.month != 3 else 60),
                    "status": "expected",
                }
            )
            rows.append(
                {
                    "company_id": c.id,
                    "event_type": "shareholding",
                    "period_end": next_q,
                    "due_date": next_q + timedelta(days=21),
                    "status": "expected",
                }
            )
            transcript_due = self.lq + timedelta(days=50 + i)
            rows.append(
                {
                    "company_id": c.id,
                    "event_type": "transcript",
                    "period_end": self.lq,
                    "due_date": transcript_due if i not in (3, 6) else t + timedelta(days=i % 5 + 1),
                    "status": "overdue" if i in (1, 8) else ("expected" if i in (3, 6) else "received"),
                    "notes": "Concall held; transcript not filed (DEMO)" if i in (1, 8) else None,
                }
            )
            if i in (0, 2, 5, 9, 11):
                rows.append(
                    {
                        "company_id": c.id,
                        "event_type": "board_meeting",
                        "period_end": next_q,
                        "due_date": t + timedelta(days=i % 6 + 1),
                        "scheduled_date": t + timedelta(days=i % 6 + 1),
                        "status": "announced",
                        "notes": "Board meeting to consider fund raising (DEMO)",
                    }
                )
            if i in (4, 7):
                rows.append(
                    {
                        "company_id": c.id,
                        "event_type": "governance",
                        "period_end": self.lq,
                        "due_date": t + timedelta(days=2 + i % 3),
                        "status": "expected",
                    }
                )
        self._insert(m.ExpectedEvent, rows)

    # .................................................................. people
    def people(self) -> None:
        persons = []
        for k, name in enumerate(PERSON_NAMES):
            p = m.Person(
                name=name,
                normalized_name=name.lower(),
                din=f"{90000001 + k}",
                profile={
                    "qualifications": ["B.Tech", "MBA", "CA", "LLB", "M.Pharm"][k % 5],
                    "experience_years": 10 + (k * 3) % 25,
                    "age": 38 + (k * 5) % 30,
                    "note": "DEMO person, not real",
                },
            )
            self.s.add(p)
            persons.append(p)
        self.s.flush()
        roles = [
            ("chairman", "Promoter"),
            ("md", "Promoter"),
            ("cfo", "KMP"),
            ("cs", "KMP"),
            ("independent_director", "Independent"),
            ("independent_director", "Independent"),
        ]
        for i, c in enumerate(self.companies):
            for k, (role, cat) in enumerate(roles):
                p = persons[(i * 2 + k) % len(persons)]
                ended = role == "independent_director" and k == 5 and i in (1, 8)
                self.s.add(
                    m.CompanyRole(
                        company_id=c.id,
                        person_id=p.id,
                        role=role,
                        category=cat,
                        start_date=date(2012 + (i + k) % 10, 4, 1),
                        end_date=self.today - timedelta(days=30 + i) if ended else None,
                        end_reason="Resigned citing pre-occupation (DEMO)" if ended else None,
                        meta={"demo": True},
                    )
                )
        self.s.flush()
        self._persons = persons

    # .................................................................. flags, ratings, regulatory
    def risk(self) -> None:
        rules = load_yaml("redflags").get("rules") or {}
        flag_specs = [
            (1, "promoter_pledge_high", {"pledged_pct_of_promoter": 44.7, "threshold": 25}),
            (1, "surveillance_entry", {"measure": "ASM_LT", "stage": "I"}),
            (1, "late_filings", {"count_in_8_quarters": 3}),
            (8, "credit_rating_default", {"agency": "DEMO CRA", "rating": "D"}),
            (8, "issuer_not_cooperating", {"agency": "DEMO CRA"}),
            (8, "independent_director_resignation", {"person": "DEMO person"}),
            (5, "cfo_far_below_pat", {"cfo_to_pat_3y": [0.31, 0.42, 0.38]}),
            (5, "receivables_outgrow_sales", {"receivable_growth_pct": 41, "sales_growth_pct": 9}),
            (10, "equity_dilution", {"issues_in_3_years": 3}),
            (3, "high_related_party_transactions", {"pct_of_revenue": 14.2}),
            (6, "other_income_dependence", {"pct_of_pbt": 33}),
            (2, "rating_downgrade", {"from": "BBB+", "to": "BBB"}),
        ]
        for k, (i, rule, ev) in enumerate(flag_specs):
            spec = rules.get(rule, {})
            c = self.companies[i]
            self.s.add(
                m.Flag(
                    company_id=c.id,
                    rule_id=rule,
                    severity=spec.get("severity", "warning"),
                    title=spec.get("title", rule.replace("_", " ").capitalize()),
                    evidence={**ev, "demo": True},
                    first_seen=_dt(self.today - timedelta(days=2 + k * 5)),
                    last_seen=_dt(self.today - timedelta(days=1)),
                    status="open",
                )
            )
        self.s.add(
            m.Flag(
                company_id=self.companies[0].id,
                rule_id="promoter_pledge_rising",
                severity="warning",
                title=rules.get("promoter_pledge_rising", {}).get("title", "Promoter pledge rising"),
                evidence={"demo": True},
                first_seen=_dt(self.today - timedelta(days=200)),
                last_seen=_dt(self.today - timedelta(days=120)),
                status="closed",
            )
        )
        self.s.add(
            m.Flag(
                company_id=self.companies[4].id,
                rule_id="info_new_concall",
                severity="info",
                title="Company started quarterly earnings calls (DEMO)",
                evidence={"demo": True},
                first_seen=_dt(self.today - timedelta(days=4)),
                last_seen=_dt(self.today - timedelta(days=1)),
                status="open",
            )
        )
        agencies = ["CRISIL", "ICRA", "CARE", "India Ratings"]
        ladder = ["AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-", "BB+"]
        for i, c in enumerate(self.companies):
            start = 2 + i % 5
            for k in range(3):
                idx = start + (1 if (i == 2 and k == 2) else 0)
                action = "reaffirmed" if k else "assigned"
                rating = ladder[min(idx, len(ladder) - 1)]
                outlook = "Stable"
                inc = False
                if i == 2 and k == 2:
                    action, outlook = "downgraded", "Negative"
                if i == 8 and k == 2:
                    action, rating, outlook, inc = "downgraded", "D", None, True
                self.s.add(
                    m.RatingAction(
                        company_id=c.id,
                        agency=agencies[i % len(agencies)],
                        instrument="Long-term bank facilities" if k != 1 else "Non-convertible debentures",
                        amount_cr=Decimal(str(50 * (i + 1))),
                        rating=f"{agencies[i % len(agencies)]} {rating}" if rating != "D" else "D",
                        outlook=outlook,
                        action=action,
                        action_date=self.today - timedelta(days=400 * (2 - k) + 30 + i),
                        issuer_not_cooperating=inc,
                        rationale_url=f"https://example.com/demo/{c.isin}/rating-{k}.html",
                        source_ref=f"demo-rating-{c.isin}-{k}",
                    )
                )
        self.s.add(
            m.SurveillanceStatus(
                company_id=self.companies[1].id,
                exchange="NSE",
                measure="ASM_LT",
                stage="I",
                start_date=self.today - timedelta(days=20),
                as_of=self.today - timedelta(days=1),
            )
        )
        self.s.add(
            m.SurveillanceStatus(
                company_id=self.companies[8].id,
                exchange="BSE",
                measure="GSM",
                stage="II",
                start_date=self.today - timedelta(days=90),
                as_of=self.today - timedelta(days=1),
            )
        )
        persons = self._persons
        reg = [
            (
                8,
                None,
                "SEBI",
                "order",
                "Adjudication order in the matter of DEMO Griha Credit Ltd",
                2_500_000,
                "confirmed",
            ),
            (
                1,
                None,
                "NSE",
                "fine",
                "Fine for delayed submission of financial results (Reg 33) - DEMO",
                118_000,
                "confirmed",
            ),
            (
                8,
                persons[(8 * 2 + 1) % len(persons)].id,
                "SEBI",
                "debarment",
                "Interim order against a DEMO promoter",
                None,
                "needs_review",
            ),
        ]
        for k, (i, pid, regulator, atype, title, amount, status) in enumerate(reg):
            self.s.add(
                m.RegulatoryAction(
                    company_id=self.companies[i].id,
                    person_id=pid,
                    regulator=regulator,
                    action_type=atype,
                    title=title,
                    order_date=self.today - timedelta(days=60 + 90 * k),
                    amount=Decimal(amount) if amount else None,
                    url=f"https://example.com/demo/orders/{k}.html",
                    entities=[self.companies[i].name],
                    match_confidence=0.95 if status == "confirmed" else 0.6,
                    match_status=status,
                    source_ref=f"demo-reg-{k}",
                )
            )
        self.s.flush()

    # .................................................................. management
    def management(self) -> None:
        metrics = [
            ("revenue_growth", "Revenue growth of 15-18% in FY{fy}", 15, 18, "%"),
            ("ebitda_margin", "EBITDA margin of about 16% for FY{fy}", 16, 16, "%"),
            ("capex", "Capex of Rs 150 crore in FY{fy}", 150, 150, "INR cr"),
            (
                "plant_commissioning",
                "New plant to start commercial production in Q3 FY{fy}",
                None,
                None,
                None,
            ),
            ("debt_reduction", "Net-debt free by March {fy}", None, None, None),
            ("order_inflow", "Order inflow of Rs 1,000 crore in FY{fy}", 1000, 1000, "INR cr"),
        ]
        statuses = ["met", "partly_met", "missed", "pending", "met", "dropped", "pending", "unverifiable"]
        for i, c in enumerate(self.companies):
            transcripts = [d for d in self.docs[c.id] if d.doc_type == "transcript"]
            if not transcripts or i not in PILOT:
                continue
            for k in range(6):
                src = transcripts[k % len(transcripts)]
                metric, target, lo, hi, unit = metrics[(i + k) % len(metrics)]
                fy = (src.period_end.year + (1 if src.period_end.month > 3 else 0)) % 100 + (k % 2)
                status = statuses[(i + k) % len(statuses)]
                resolved = status in ("met", "partly_met", "missed", "dropped")
                later = transcripts[-1]
                self.s.add(
                    m.Guidance(
                        company_id=c.id,
                        made_in_document_id=src.id,
                        made_on=src.published_at.date() if src.published_at else None,
                        speaker=PERSON_NAMES[(i * 2 + 1) % len(PERSON_NAMES)] + " (MD)",
                        metric=metric,
                        target_text=target.format(fy=fy),
                        target_low=lo,
                        target_high=hi,
                        unit=unit,
                        due_period_end=date(2000 + fy, 3, 31),
                        quote=f"We expect {target.format(fy=fy).lower()}, given the strong order pipeline. (DEMO quote)",
                        page=3 + k,
                        status=status,
                        resolved_on=later.published_at.date() if resolved and later.published_at else None,
                        resolution_document_id=later.id if resolved else None,
                        resolution={"actual": "DEMO actual value", "note": f"Status {status} (demo)"}
                        if resolved
                        else {},
                        model="qwen3:4b",
                        prompt_version="guidance-v1",
                    )
                )
            for k, doc in enumerate(transcripts):
                score = max(
                    -1.0, min(1.0, 0.45 - 0.12 * (i % 4) + self.rnd.gauss(0, 0.12) - (0.5 if i == 8 else 0))
                )
                label = "positive" if score > 0.2 else ("negative" if score < -0.2 else "neutral")
                self.s.add(
                    m.ExtractedFact(
                        company_id=c.id,
                        document_id=doc.id,
                        module="management_tone",
                        key="tone_score",
                        value={"score": round(score, 2), "label": label, "evasive_answers": (i + k) % 4},
                        period_end=doc.period_end,
                        quote="We remain confident about demand and our execution capability. (DEMO quote)",
                        page=2 + k,
                        confidence=round(self.rnd.uniform(0.6, 0.95), 2),
                        validated=k % 3 != 2,
                        validation_note=None if k % 3 != 2 else "Quote not found on the stated page (demo)",
                        model="qwen3:4b",
                        prompt_version="tone-v1",
                    )
                )
                if k == len(transcripts) - 1:
                    self.s.add(
                        m.ExtractedFact(
                            company_id=c.id,
                            document_id=doc.id,
                            module="management_tone",
                            key="evasive_answer",
                            value={"question": "What is the margin outlook?", "assessment": "evasive"},
                            period_end=doc.period_end,
                            quote="We do not give specific guidance on margins. (DEMO quote)",
                            page=9,
                            confidence=0.7,
                            validated=True,
                            model="qwen3:4b",
                            prompt_version="tone-v1",
                        )
                    )
        self.s.flush()

    # .................................................................. reports
    def reports(self) -> None:
        reports_dir = self.data_root / "reports"
        as_of = self.today - timedelta(days=(self.today.weekday() + 1) % 7)
        for i, c in enumerate(self.companies):
            if i not in PILOT:
                continue
            for k, day in enumerate([as_of, as_of - timedelta(days=28)]):
                if k == 1 and i % 2:
                    continue
                base = reports_dir / c.isin / day.isoformat()
                base.parent.mkdir(parents=True, exist_ok=True)
                md = self._report_md(c, i, day)
                base.with_suffix(".md").write_text(md, encoding="utf-8")
                has_pdf = i != 5
                if has_pdf:
                    base.with_suffix(".pdf").write_bytes(
                        tiny_pdf(
                            [
                                f"{c.name} ({c.isin})",
                                f"Company report as of {day.isoformat()}",
                                "DEMO DATA",
                                DISCLAIMER,
                            ]
                        )
                    )
                self.s.add(
                    m.Report(
                        company_id=c.id,
                        kind="company",
                        as_of=day,
                        md_path=str(base.with_suffix(".md")),
                        pdf_path=str(base.with_suffix(".pdf")) if has_pdf else None,
                        score_total=self.total_score.get(c.id),
                        summary=f"DEMO summary: {COMPANIES[i].basic.lower()} company, revenue growth about "
                        f"{COMPANIES[i].growth * 100:.0f}% a year, EBITDA margin about {COMPANIES[i].margin * 100:.0f}%.",
                    )
                )
        digest = reports_dir / "_digest" / f"{as_of.isoformat()}.md"
        digest.parent.mkdir(parents=True, exist_ok=True)
        ranked = sorted(self.companies, key=lambda c: self.total_score.get(c.id, 0), reverse=True)[:5]
        lines = [
            f"# Weekly top ideas - {as_of.isoformat()}",
            "",
            "> DEMO DATA for website development. Not real companies.",
            "",
            "| Rank | Company | ISIN | Total score |",
            "|---:|---|---|---:|",
        ]
        lines += [
            f"| {n} | {c.name} | {c.isin} | {self.total_score.get(c.id, 0):.1f} |"
            for n, c in enumerate(ranked, 1)
        ]
        lines += ["", "---", "", DISCLAIMER, ""]
        digest.write_text("\n".join(lines), encoding="utf-8")
        self.s.add(
            m.Report(
                company_id=None,
                kind="weekly_digest",
                as_of=as_of,
                md_path=f"reports/_digest/{as_of.isoformat()}.md",  # relative to DATA_ROOT
                summary="DEMO weekly digest of the five highest total scores.",
            )
        )
        # a report whose path is outside the reports folder (the API must refuse it)
        self.s.add(
            m.Report(
                company_id=self.companies[3].id,
                kind="company",
                as_of=as_of - timedelta(days=60),
                md_path="../../settings.yaml",
                summary="DEMO broken report: its path points outside DATA_ROOT/reports.",
            )
        )
        self.s.flush()

    def _report_md(self, c: m.Company, i: int, day: date) -> str:
        d = COMPANIES[i]
        return "\n".join(
            [
                f"# {c.name} ({c.isin})",
                "",
                "> DEMO DATA. This company and all numbers are fake, for website development only.",
                "",
                f"**As of:** {day.isoformat()} | **Total score:** {self.total_score.get(c.id, 0):.1f} / 100 | "
                f"**Tier:** {c.tier} | **Price:** Rs {self.price(i):,.2f}",
                "",
                "## Summary",
                "",
                "**Strengths**",
                "",
                f"- Revenue growth of about {d.growth * 100:.0f}% a year over three years.",
                f"- EBITDA margin of about {d.margin * 100:.0f}%, above the industry median.",
                "",
                "**Risks**",
                "",
                "- Customer concentration: the top 5 customers give more than 40% of revenue.",
                "- Raw-material prices (steel, aluminium) move margins.",
                "",
                "## Financials",
                "",
                "| Metric | FY2025 | FY2026 |",
                "|---|---:|---:|",
                f"| Revenue (Rs crore) | {d.revenue_q_cr * 4 / (1 + d.growth):,.0f} | {d.revenue_q_cr * 4:,.0f} |",
                f"| EBITDA margin | {d.margin * 100 - 1:.1f}% | {d.margin * 100:.1f}% |",
                "",
                "## Management",
                "",
                "Say-do ledger: see the Management tab of the company page.",
                "",
                "## Sources",
                "",
                f"- [Annual report](https://example.com/demo/{c.isin}/annual_report.pdf), page 34",
                f"- [Earnings call transcript](https://example.com/demo/{c.isin}/transcript.pdf), page 5",
                "",
                "---",
                "",
                DISCLAIMER,
                "",
            ]
        )

    # .................................................................. pipeline
    def pipeline(self) -> None:
        now = datetime.now(UTC)
        health = [
            ("nse", "up", 0, None),
            ("bse", "up", 0, None),
            ("sebi", "degraded", 2, "HTTP 503 Service Unavailable (demo)"),
            ("crisil", "down", 7, "Connection timed out (demo)"),
            ("icra", "up", 0, None),
            ("amfi", "unknown", 0, None),
            ("news_rss", "up", 0, None),
        ]
        for source, status, fails, err in health:
            self.s.add(
                m.SourceHealth(
                    source=source,
                    status=status,
                    last_success=now - timedelta(hours=1 + fails * 6),
                    last_failure=now - timedelta(minutes=20) if fails else None,
                    last_error=err,
                    consecutive_failures=fails,
                )
            )
        self.s.flush()
        jobs = (
            [("io", "si:fetch_announcements", "todo")] * 6
            + [("io", "si:download_document", "doing")] * 2
            + [("io", "si:download_document", "succeeded")] * 25
            + [("io", "si:parse_document", "failed")] * 3
            + [("llm", "si:extract_transcript", "todo")] * 9
            + [("llm", "si:extract_annual_report", "doing")]
            + [("llm", "si:extract_transcript", "succeeded")] * 12
            + [("llm", "si:extract_rating", "failed")]
            + [("default", "si:compute_scores", "succeeded")] * 4
        )
        for queue, task, status in jobs:
            job_id = self.s.execute(
                text(
                    "INSERT INTO procrastinate_jobs (queue_name, task_name, args, status, attempts) "
                    "VALUES (:q, :t, CAST(:a AS jsonb), 'todo', 0) RETURNING id"
                ),
                {"q": queue, "t": task, "a": '{"demo": true}'},
            ).scalar_one()
            if status != "todo":
                self.s.execute(
                    text("UPDATE procrastinate_jobs SET status = 'doing', attempts = 1 WHERE id = :i"),
                    {"i": job_id},
                )
            if status in ("succeeded", "failed"):
                self.s.execute(
                    text(
                        "UPDATE procrastinate_jobs SET status = CAST(:s AS procrastinate_job_status) WHERE id = :i"
                    ),
                    {"s": status, "i": job_id},
                )

    def run(self) -> dict[str, int]:
        self.companies_and_listings()
        self.prices()
        self.financials()
        self.scores()
        self.ownership()
        self.documents()
        self.calendar()
        self.people()
        self.risk()
        self.management()
        self.reports()
        self.pipeline()
        self.s.flush()
        return {"companies": len(self.companies)}


def seed(
    url: URL | str | None = None, data_root: Path | None = None, today: date | None = None
) -> dict[str, Any]:
    """Create (or re-create) the demo database content. Returns a short summary."""
    from stockintel.api.queries import today_local

    url = make_url(url) if isinstance(url, str) else (url or demo_url())
    _check_demo(url)
    data_root = (data_root or DEMO_DATA_ROOT).resolve()
    engine = ensure_demo_database(url)
    reset(engine)
    with Session(engine) as session:
        summary = Seeder(session, data_root, today or today_local()).run()
        session.commit()
    engine.dispose()
    return {**summary, "database": url.render_as_string(hide_password=True), "data_root": str(data_root)}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Fill the stockintel_demo database with fake demo data.")
    parser.add_argument(
        "--url", help="Demo database URL (default: configured server, database stockintel_demo)"
    )
    parser.add_argument("--data-root", type=Path, default=DEMO_DATA_ROOT, help="Where demo report files go")
    args = parser.parse_args(argv)
    result = seed(args.url, args.data_root)
    print(f"Demo data written: {result}")


if __name__ == "__main__":
    main()
