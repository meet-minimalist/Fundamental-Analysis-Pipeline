# Plan: Autonomous fundamental-analysis system for Indian stocks ("StockIntel")

## Context
You want a system that runs 24x7 without Claude. On a schedule, the system must find, download and read the filings of all NSE and BSE companies. It must analyze business, finances, management, governance and risk. It must write a detailed report for each stock that is worth investment, and show all results on a website. The pipeline must use free, local, open-source models. It must not use Claude. US stocks come later.

## Decisions from your answers
| Topic | Decision |
|---|---|
| Hosting | This PC now. Design for a later move to a cloud VM or a Raspberry Pi. |
| Universe | **Pilot first: 50 random small-cap stocks.** Then all NSE + BSE (approx. 5,500 unique companies, key = ISIN). US later, through a "market adapter". |
| Work folder | `D:\d\StockMarketAnalysis\fundamental_analysis_pipeline` (empty now; I make it a Git repository). |
| Build method | Parallel subagents, each owns its own folders (see "Execution" below). |
| LLM | No Claude. Local open-source models through Ollama. One LLM gateway, so a change of model or server is a config change. |
| Output | Local website. Each report is also saved as Markdown and PDF. |
| Languages | Python 3.12 for the pipeline and API. TypeScript + React for the website. |

## Facts about this PC, and what they change
- CPU Ryzen 5 5600H (6 cores), RAM 16 GB, GPU RTX 3050 Laptop (4 GB VRAM). Installed: Python 3.12, Git, Node, WSL2 Ubuntu. Not installed: Docker, Ollama.
- **Free disk is too small:** 19 GB on C:, 27 GB on D:. Raw PDFs for all companies are approx. 140 GB per year (5 years of history ≈ 700 GB).
  - Pilot (50 stocks, 5 years): approx. 7 GB → fits on D:.
  - Before the full universe: attach a 1-2 TB external SSD/HDD (strongly recommended).
  - Until then: keep raw PDFs only for "deep tier" companies. For the others, keep compressed text + source URL (download again when necessary). The data folder (`DATA_ROOT`) is one config value.
- **4 GB VRAM = only small models (3-4B parameters, 4-bit).** Therefore:
  - All numbers come from structured data (XBRL) and Python code. The LLM never calculates.
  - The LLM reads only the relevant sections of a document, not the full report.
  - Deep LLM analysis runs only for a "deep tier" (default 500 companies, set in config). All companies get the no-LLM analysis.
  - One LLM job at a time on the GPU. Estimate: 1-2 min per annual report (relevant sections), less than 1 min per transcript.
- Laptop 24x7: set the power plan to "never sleep", keep it cool, make every job safe to run again after a restart.

## Architecture
```
            ┌──────────── Scheduler + job queue (Procrastinate, in Postgres) ────────────┐
Sources ─► Collectors ─► Raw store ─► Parsers ─► Extractors ─► Analytics ─► Scoring ─► Reports ─► Website
NSE/BSE    (adapters,    (files,     (PyMuPDF,  (XBRL→numbers; (ratios,    (pillars,  (MD+PDF)   (FastAPI
SEBI/CRAs   rate limit,   SHA-256)    Docling,   LLM→facts with  peers,      tiers,                + React)
AMFI/news   health)                   OCR)       quote + page)   ledger…)    red flags)
             └──────────── PostgreSQL + pgvector (all data, queue, embeddings) ────────────┘
                                         ▲
                       Ollama on Windows (local LLM + embeddings, GPU)
```
- Job queue: Procrastinate (Postgres-based: cron tasks, retries, locks, priorities). No Redis.
- Two worker pools: `io` (downloads, parsing, several jobs at once) and `llm` (one job at a time).

## Runtime on this PC (and later)
- WSL2 Ubuntu + Docker Engine + Docker Compose (no Docker Desktop necessary). Services: `postgres` (pgvector), `worker-io`, `worker-llm`, `scheduler`, `api` (also serves the website), `searxng` (free self-hosted search, for third-party reports).
- Ollama runs natively on Windows (direct GPU access). Containers call it through WSL mirrored networking.
- Move the WSL disk image to D: or to the external drive. Limit WSL RAM to approx. 10 GB in `.wslconfig`.
- Windows Task Scheduler starts WSL and Ollama at logon. Docker restart policy: `unless-stopped`.
- Later, cloud VM: the same compose file, plus an `ollama` service on a GPU VM or a remote LLM server.
- Later, Raspberry Pi 5 (ARM64): run all services except the LLM. Point the LLM gateway to this PC or another GPU machine. All images must support ARM64.

## Data sources
| Need | Source | Format | Frequency |
|---|---|---|---|
| Company master, symbols | NSE equity list, BSE scrip list; ISIN joins them | CSV/JSON | daily |
| Prices, market cap | NSE + BSE bhavcopy | CSV | daily after close |
| Industry, peer groups | NSE 4-level industry classification | CSV | monthly |
| Size category | AMFI large/mid/small-cap list | XLS | Jan + Jul |
| Announcements + attached PDFs (results, transcripts, presentations, order wins, M&A, auditor/KMP changes, ratings) | NSE + BSE corporate-announcement feeds | JSON + PDF | 15 min (08:00-23:00 IST), hourly at night |
| Board meeting / results dates | NSE event calendar, BSE forthcoming results | JSON | daily |
| Financials (P&L each quarter; balance sheet + cash flow half-yearly), segments | Exchange XBRL (Integrated Filing - Financial) | XBRL | on filing |
| Annual reports, BRSR | NSE/BSE annual-report filings (Reg 34) | PDF | on filing (peak Jul-Sep) |
| Shareholding, pledge, insider trades, SAST | Exchange filings | XBRL/JSON | quarterly / on event |
| Board, committees | Exchange XBRL (Integrated Filing - Governance) | XBRL | quarterly |
| Credit rating history | Reg 30 filings + CRA sites (CRISIL, ICRA, CARE, India Ratings, Acuité, Infomerics, Brickwork) | HTML/PDF | daily |
| Surveillance | NSE/BSE ASM, GSM, ESM, IBC, T2T, Z-group, suspended lists | CSV/HTML | daily |
| Regulatory actions | SEBI orders (adjudication, settlement, interim, final), SEBI debarred list, exchange fines for LODR non-compliance | HTML/PDF | daily |
| Insolvency | IBBI insolvency lists | HTML | weekly |
| Directors, other directorships, company status | MCA21 public pages without captcha, annual-report and AGM-notice profiles, disqualified-director lists | HTML/PDF | monthly |
| Market size / share | Industry bodies (SIAM, FADA, AMFI, IRDAI, TRAI, RBI, CEA, DGCA …), DRHP/RHP industry chapters (SEBI site), company presentations | mixed | monthly / on filing |
| Raw-material source countries | Commerce Ministry Export-Import Data Bank (HS code by country; industry level, not company level) | HTML | monthly |
| Third-party research | Public broker reports (ICICI Securities, Motilal Oswal, Kotak, HDFC Securities …), industry reports (McKinsey, BCG, IBEF, CRA sector outlooks). Found by SearXNG with an allow-list of domains | PDF/HTML | weekly |
| News | Google News RSS per company, business-news RSS | RSS | hourly |

Source rules: no captcha bypass, no login-protected pages, obey robots.txt and site terms, polite rate limits, cache all responses, generic User-Agent, no personal data in requests. If a source blocks access, the website marks it "down" and the system continues with other sources (for example BSE instead of NSE). Each adapter has saved sample responses for tests, because NSE/BSE formats change.

## Filing calendar engine
- Statutory rules in `config/calendar.yaml` (confirm each rule against current SEBI LODR at build time):
  - Quarterly results: 45 days after quarter end; Q4/annual: 60 days.
  - Board-meeting notice for results: at least 2 working days before.
  - Shareholding pattern and governance report: approx. 21-30 days after quarter end.
  - Concall audio: 24 hours; transcript: 5 working days.
  - Annual report: before AGM (AGM by 30 Sep for March year-end) → peak Jul-Sep.
  - Credit rating changes: 24 hours (Reg 30).
- Actual dates come from board-meeting notices and exchange event calendars.
- For each company and period the engine makes "expected events": expected → announced → received → processed, or overdue.
- Overdue filings become a transparency red flag. The website shows the calendar.

## Document pipeline
1. Download → SHA-256 → skip duplicates → `DATA_ROOT/raw/{ISIN}/{doc_type}/{period}/`.
2. Classify: rules on announcement category and title first; small LLM only when the rules are not sure.
3. Parse: PyMuPDF for text PDFs (fast, keeps page numbers); Docling for deep tier and table pages; OCR (RapidOCR or Tesseract) for scanned PDFs (low text per page).
4. Split annual reports into sections: directors' report, MD&A, corporate governance, BRSR, auditor's report (KAM, CARO), standalone and consolidated statements, notes (segments, related parties, contingent liabilities, borrowings), director profiles.
5. Chunk + embed (local embedding model) into pgvector, for search and evidence lookup.
6. Save extracted text compressed (gzip). Raw PDF retention follows the storage policy.

## LLM layer (local, no Claude)
- `pipeline/llm/gateway.py`: one function `complete(task, prompt, schema)`. Adapters: Ollama API and any OpenAI-compatible server (llama.cpp, vLLM, LM Studio). Model per task in `config/llm.yaml`.
- Start models (examples; select with the golden-set eval at build time): a 4B instruct model, 4-bit (for example Qwen3-4B) for extraction and narrative; Gemma 3 4B as an option for chart images in presentations; a small embedding model (for example bge-m3 or nomic-embed-text); FinBERT on CPU for sentence tone. Better hardware later → bigger model, config change only.
- Every extraction uses JSON-schema-constrained output.
- **Evidence rule:** each extracted fact must have a verbatim quote and a page number. A validator fuzzy-matches the quote against the source text (rapidfuzz). No match → fact rejected. Numbers in text are checked against XBRL where possible.
- Each fact stores model name and prompt version, so the system can re-run after a model change.

## Analysis modules (your points + additions)
| # | Module | Output | Main inputs | LLM |
|---|---|---|---|---|
| 1 | Business profile | Products, segments, revenue mix, geography, moat notes | AR, presentations | yes |
| 2 | Growth | Revenue/EBITDA/PAT/EPS YoY, QoQ, 3Y/5Y CAGR, segment growth | XBRL | no |
| 3 | Management tone | Tone score per quarter, trend, evasive Q&A answers | transcripts | yes + FinBERT |
| 4 | Management credibility ("say-do") | Guidance ledger: promise, metric, target, due period, quote → later met / partly / missed / dropped; hit rate | transcripts, presentations, later results | LLM extracts; code checks numeric targets; LLM checks text targets ("plant starts in Q3") |
| 5 | Transparency | Concall held? presentation? segment detail? filing delays, exchange clarifications, restatements, auditor qualifications, guidance specificity | all | mostly no |
| 6 | Key people | Directors + KMP: qualifications, experience, tenure, other directorships. Flags: SEBI orders, links to insolvent or struck-off companies, disqualified lists, resignations (independent directors, auditor, CFO) with reasons, pay vs profit | governance XBRL, AR, AGM notices, SEBI, MCA, IBBI | yes (profiles) + rules |
| 7 | Regulatory + ratings | SEBI actions, exchange fines, surveillance status, AMFI category, credit rating + outlook history per quarter (upgrades, downgrades, "Issuer Not Cooperating", default) | SEBI, exchanges, CRAs | light |
| 8 | M&A | Deals, value vs market cap, schemes, open offers; later check: did the deal deliver? | Reg 30, AR | yes |
| 9 | Supply chain | Raw materials, imported %, source countries, named suppliers (if disclosed), commodity exposure; industry import-country mix | AR, transcripts, trade data | yes |
| 10 | Customers | Geography split, export %, customers > 10% of revenue (Ind AS 108), top-N customer %, government dependence | AR notes, presentations | yes |
| 11 | Financial health vs peers | Margins, ROE, ROCE, debt/equity, interest cover, working-capital days, CFO/EBITDA, FCF; forensic scores (Beneish M, Piotroski F, Altman Z'', accruals, other-income share, contingent liabilities / net worth, related-party size); percentiles in the same industry. Separate templates for banks, NBFCs, insurers (NIM, GNPA/NNPA, CASA, capital adequacy, credit cost) | XBRL | no |
| 12 | Order book | Order book, inflows, order book / revenue (years of visibility), trend; Reg 30 order wins added up | presentations, transcripts, Reg 30 | yes (order-driven industries only) |
| 13 | Capital allocation | Use of cash: capex (gross block, CWIP), R&D, acquisitions, dividends, buybacks, debt repayment, people (employee cost, BRSR headcount); incremental ROCE; capex promises vs commissioning | XBRL, AR, ledger | partly |
| 14 | Market position | Market share from industry data where available; else "share of listed-peer revenue" per quarter with trend; presentation/DRHP claims with source | industry data, peers, DRHP | partly |
| 15 | Valuation (added) | P/E, EV/EBITDA, P/B, FCF yield vs own 5-10 year history and peers; reverse DCF (growth that the price implies) | prices, XBRL | no |
| 16 | Ownership (added) | Promoter holding + pledge trend, FII/DII/MF changes, insider and bulk/block deals, preferential issues/warrants (dilution) | exchange filings | no |
| 17 | Audit quality (added) | Opinion type, KAMs, CARO remarks, auditor changes and tenure, going-concern notes | AR | yes |
| 18 | Investability (added) | Free float, average traded value; removes untradable stocks | prices | no |
| 19 | News + events (added) | Event type + tone | RSS | small LLM |
| 20 | Third-party views (added) | Summary of broker/industry reports, target prices, their view vs our view | SearXNG results | yes |
| 21 | ESG (added) | BRSR Core indicators | AR | partly |

## Scoring, tiers, red flags
- Seven pillars, weights in `config/scoring.yaml`: Business quality, Growth, Financial health, Management & governance, Valuation, Ownership, Risk. Percentiles inside the same industry. Each pillar shows its parts, so every score has an explanation.
- Red-flag rules in `config/redflags.yaml`:
  - Exclusion: for example auditor resigns with concerns, rating default, SEBI fraud order against promoters, going-concern doubt.
  - Warning: for example high or rising pledge, CFO far below profit for 3 years, receivables grow faster than sales, ASM/GSM entry, repeated late filings, independent-director resignations.
- Tiers (automatic, weekly):
  - Tier A, all companies: structured data, ratios, flags, scores. No LLM.
  - Tier B, all companies: light LLM on small documents (rating rationales, Reg 30 events, resignation letters).
  - Tier C, deep tier (default 500): top scores + your watchlist + companies with new major events. Full annual report, transcripts, presentations, ledger, report.
- "Worth investment" list = Tier C companies with a high total score and no exclusion flag. Ranked weekly.

## Reports and website
- Fact pack (JSON): all numbers and facts of a company, with sources. Python makes it. The LLM writes only the narrative from the fact pack. Numbers in the text come from the template, not from the LLM.
- Company report: snapshot (score, tier, price, valuation) → summary (strengths, risks, what changed) → business and growth → management (tone, say-do ledger, transparency) → people and governance → regulatory, ratings, flags → M&A and capital allocation → supply chain and customers → order book → financials vs peers → market position → valuation → third-party views → sources (each claim links to document + page) → disclaimer.
- Weekly "top ideas" digest and a daily alerts page.
- Files: `DATA_ROOT/reports/{ISIN}/{date}.md` and `.pdf` (Markdown → HTML → PDF with Playwright/Chromium).
- Website: FastAPI JSON API + React (Vite, Apache ECharts, TanStack Table). Localhost only for now.
  - Home: alerts, top ideas, filings due this week.
  - Screener: filter on any metric, score or flag.
  - Company page tabs: Overview, Financials, Peers, Management (ledger, tone), People, Flags & ratings, Documents, Timeline, Reports.
  - Calendar, Filings feed, Red flags, Reports library.
  - Pipeline health: queue size, failed jobs, source status, disk use, LLM backlog.
  - Settings: weights, thresholds, watchlist, deep-tier size.

## Storage
- PostgreSQL 16 + pgvector. Main tables: `company`, `listing`, `person`, `company_role`, `document`, `document_section`, `chunk` (embedding), `expected_event`, `announcement`, `financial_fact` (normalized line item, standalone/consolidated, period), `shareholding`, `pledge`, `insider_trade`, `price_daily`, `rating_action`, `surveillance_status`, `regulatory_action`, `extracted_fact` (value JSON, quote, page, confidence, model, prompt_version, validated), `guidance` (promise, status, evidence), `flag`, `score`, `report`. Queue tables come from Procrastinate. Migrations with Alembic.
- Files: `DATA_ROOT/raw`, `/text`, `/reports`, `/backups`. Daily `pg_dump` (keep 14).

## Schedule (24x7, IST)
| When | Jobs |
|---|---|
| Every 15 min 08:00-23:00; hourly at night | NSE + BSE announcement feeds → new documents into the queue |
| Daily 19:00 | Prices, surveillance lists, pledges, insider/bulk deals, event calendar, valuations |
| Daily 22:00 | SEBI orders, rating actions, news; scores for changed companies |
| Night | LLM queue runs by priority |
| Sunday | Peers, tiers, weekly digest, third-party search, eval smoke test, cleanup |
| Monthly | Industry data, director refresh, AMFI category (Jan/Jul) |
| Idle time | History backfill (default 5 years), lowest priority |

LLM queue priority: watchlist new filing > deep-tier new filing > tier B item > backfill. All jobs are idempotent.

## Project layout
```
stockintel/
  docker-compose.yml  .env.example  pyproject.toml (uv)
  config/       settings.yaml sources.yaml calendar.yaml llm.yaml scoring.yaml redflags.yaml
  pipeline/
    core/          config, db (SQLAlchemy 2), storage, http client, entity resolution, logging
    markets/india/ nse.py bse.py sebi.py amfi.py mca.py ibbi.py cra/ industry/ news.py
    markets/us/    (later: SEC EDGAR)
    thirdparty/    searxng discovery, report fetchers
    calendar/      statutory rules, expected events
    documents/     fetch, classify, parse (pymupdf, docling, ocr), sections, chunks, embeddings
    xbrl/          parsers, line-item taxonomy, bank/NBFC/insurer templates
    llm/           gateway, prompts/, schemas/, validators
    extract/       annual_report/, transcript.py, presentation.py, rating.py, reg30.py
    analytics/     growth ratios forensic peers valuation ownership capital_allocation order_book
                   market_share guidance_ledger governance people supply_chain customers
    scoring/       pillars, redflags, tiers
    reports/       fact_pack, templates/, narrative, render (md, pdf)
    jobs/          tasks, schedules, priorities
    api/           FastAPI app
  web/           React + Vite + TypeScript
  migrations/    Alembic
  tests/         unit tests with saved samples, golden-set eval
```

## Build phases (each phase gives a working result)
0. Foundation: repo, uv, config, Docker in WSL2, Postgres + pgvector, Alembic, HTTP client, storage, Procrastinate workers, Ollama + models.
1. Universe + market data: company master (NSE + BSE by ISIN), prices, industries, AMFI category, surveillance. Website: company search and list.
2. Calendar + ingestion: announcement feeds, event calendar, statutory rules, document download / dedupe / classify. Website: calendar and filings feed.
3. Structured financials: XBRL (results, shareholding, governance), normalized taxonomy, ratios, growth, forensic, peers, valuation. Website: screener, financials, peers. **→ First useful version for all stocks, without LLM.**
4. Parsing + LLM extraction: parsers, sections, embeddings, gateway, extractors, evidence validator, golden-set eval.
5. Ratings, regulatory, people: CRA history, SEBI/exchange actions, people graph, red-flag engine.
6. Management: guidance ledger, resolution, tone, transparency score.
7. Business modules: profile, supply chain, customers, order book, capital allocation, M&A, market share.
8. Third-party research: SearXNG, broker and industry report discovery, summaries.
9. Scoring, tiers, reports: pillars, tiers, fact pack, MD/PDF reports, weekly digest, report pages.
10. 24x7 operations: full schedule, priorities, backfill, pipeline-health page, backups, disk guard.
11. Later: US adapter (SEC EDGAR APIs), move to cloud VM or Raspberry Pi, distribution.

## Execution: pilot first, parallel subagents
**Pilot universe:** 50 small-cap stocks. Random sample with a fixed seed from the current Nifty Smallcap 250 list, spread across sectors (so banks/NBFCs, manufacturing, IT, pharma etc. are all tested). Saved in `config/universe.yaml`; you can edit it. All 50 are deep tier. Their industry peers get only Tier A data (for peer comparison).

**File ownership rule:** each subagent writes only in its own folders. Shared files (`pyproject.toml`, DB models, migrations, `config/`, contracts) belong to me. A subagent that needs a shared change reports it, and I make it. I commit after each wave.

**Wave 0 — I do this (contracts first):** Git repo, uv project with all known dependencies, folder layout, config loader, full DB schema (SQLAlchemy models + first Alembic migration), shared Pydantic contracts per module, HTTP client (rate limit, retries, robots.txt), storage, LLM gateway interface, Procrastinate setup, docker-compose (Postgres + pgvector, SearXNG), pilot universe file.

**Wave 1 — 5 subagents in parallel:**
| Agent | Owns | Delivers |
|---|---|---|
| A Exchange data | `markets/india/nse.py`, `bse.py`, universe sampler | Company master, prices, announcements + PDFs, event calendar, XBRL and annual-report download; saved samples + tests |
| B Financial engine | `xbrl/`, `analytics/{growth,ratios,forensic,peers,valuation,ownership}` | XBRL parsers, normalized taxonomy (incl. banks/NBFCs), ratio/forensic/valuation functions; tests |
| C Documents + LLM | `documents/`, `llm/`, `extract/` | PyMuPDF/Docling/OCR parsers, annual-report section splitter, chunks/embeddings, Ollama gateway, schema extraction, evidence validator, golden-set eval harness |
| D Risk data | `markets/india/{sebi,amfi,cra/,ibbi,mca,news}` | SEBI orders, exchange fines, surveillance lists, rating history, IBBI, director data, news RSS |
| E Website | `api/`, `web/` | FastAPI endpoints on the schema; React pages (home, screener, company tabs, calendar, filings, flags, reports, pipeline health) |

**Wave 2 — 4 subagents in parallel (after Wave 1 review):**
| Agent | Owns | Delivers |
|---|---|---|
| F Calendar + jobs | `calendar/`, `jobs/` | Statutory rules, expected events, schedules, priorities, backfill |
| G Management | `analytics/{guidance_ledger,governance,people}` + their extractors | Say-do ledger, tone, transparency, people red flags |
| H Business modules | `analytics/{supply_chain,customers,order_book,capital_allocation,market_share}`, M&A, industry sources | Modules 1, 8-10, 12-14 |
| I Scoring + reports + third-party | `scoring/`, `reports/`, `thirdparty/` | Pillars, red-flag rules, tiers, fact pack, MD/PDF reports, SearXNG discovery |

**Wave 3 — I do this:** integration, full run on the 50 pilot stocks, verification, soak test.

**Things you must do (I give the exact commands at the right time):** install Ollama for Windows and pull the models; install Docker Engine in WSL Ubuntu (needs your sudo password). Until then, the subagents build and test the parts that do not need a database or a model.

## Verification
- Unit tests for each parser with saved real samples (JSON, XBRL, PDF pages).
- Golden-set eval (15-20 companies from different sectors, hand-checked answers): extraction precision/recall, quote-match rate, numeric accuracy against XBRL. Run it before any model or prompt change.
- Red-flag back-test: known past governance failures must show warnings before the event date.
- End-to-end: run for the 50 pilot companies; open each company page and report; click source links (sample of 10 per company) and check the page.
- Soak test: 72 hours unattended, with one PC restart. Check failed-job rate, queue drain, disk growth, recovery.

## Risks and limits
- Sources change or block access → adapters with saved samples, health page, fallback source.
- Small local models make mistakes → numbers from code only, quote validation, confidence values, golden-set eval, bigger model when hardware allows.
- Companies often do not disclose suppliers, customer names or market share → the report says "not disclosed", and this lowers the transparency score.
- Name matching (SEBI orders, people) can give false matches → require two identifiers (name + DIN/CIN where shown), else "needs review".
- Disk space and laptop reliability (see above).
- Legal: personal research only. If you publish recommendations later, SEBI Research Analyst rules apply. Third-party reports stay private; the system stores only summaries in reports.

## Open items (later)
- Your special role for me (you will explain later).
- Report distribution.
- US stocks.
