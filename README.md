# Fundamental-Analysis-Pipeline (StockIntel)

Autonomous, 24x7 fundamental-analysis pipeline for Indian listed companies (NSE + BSE; US later).

The system finds, downloads and reads company filings on a schedule. It analyzes business,
growth, finances, management credibility, governance, people, regulatory history, ratings,
supply chain, customers, order book, capital allocation and market position. It writes a
report for each company (Markdown + PDF) and shows everything on a local website.

All language-model work runs on **free, local, open-source models** (Ollama). All numbers come
from structured data (XBRL) and deterministic Python code; the model only extracts text facts
(with a verbatim quote and page number) and writes narrative.

> Personal research tool. Not investment advice.

## Status

Pilot: 50 small-cap companies (`config/universe.yaml`). See `docs/PLAN.md` for the design.

## Layout

```
config/            YAML settings (sources, calendar, LLM, scoring, red flags, universe)
src/stockintel/
  core/            config, DB models, contracts, HTTP client, storage, periods
  markets/india/   NSE, BSE, SEBI, AMFI, CRAs, IBBI, MCA, news adapters
  xbrl/            XBRL parsers and line-item taxonomy
  documents/       PDF download, parse (PyMuPDF / Docling / OCR), sections, chunks
  llm/             local LLM gateway (Ollama / OpenAI-compatible), prompts, schemas
  extract/         document-type extractors with evidence validation
  analytics/       growth, ratios, forensic, peers, valuation, ownership, ledger, ...
  calendar_engine/ statutory deadlines and expected filings
  scoring/         pillars, red flags, tiers
  reports/         fact pack, Markdown/PDF reports
  thirdparty/      third-party research discovery (SearXNG)
  jobs/            Procrastinate tasks and schedules
  api/             FastAPI backend for the website
web/               React + Vite website
migrations/        Alembic migrations
tests/             unit tests (saved samples), golden-set eval
```

## Quick start (development, Windows)

```powershell
python -m pip install --user uv
python -m uv sync --all-extras --group dev
.venv\Scripts\python -m pytest
```

Database, local LLM and scheduler setup: see `docs/SETUP.md`.
