# StockIntel website (API + React app)

FastAPI JSON API under `/api` and the React site from `web/dist` at `/`. Local only
(binds `127.0.0.1`). Every page shows: *Personal research tool. Not investment advice.*

## Run

```powershell
cd web; npm install; npm run build; cd ..        # once, and after frontend changes
.venv\Scripts\stockintel web serve               # http://127.0.0.1:8000 (settings.web)
```

API docs: http://127.0.0.1:8000/api/docs. Frontend development with hot reload:
`stockintel web serve` in one terminal, `cd web; npm run dev` in another, then open
http://127.0.0.1:5173 (Vite sends `/api` to port 8000; CORS allows only this dev server).

npm scripts in `web/`: `dev`, `build` (output `web/dist`), `typecheck`, `lint`.

## Demo data (development only)

`demo_seed.py` fills a **separate** database `stockintel_demo` on the embedded PostgreSQL
server with fake companies ("DEMO ..." names, ISINs `INE0DEMO0001`-`INE0DEMO0012`). It never
writes to the main `stockintel` database (it refuses any other database name). Report files go
to `data/demo/reports`.

```powershell
# 1. Server base URL (starts the embedded server when needed), e.g.
#    postgresql+psycopg://postgres:@127.0.0.1:55299/stockintel
.venv\Scripts\stockintel db url

# 2. Create stockintel_demo (Base.metadata.create_all + job-queue tables) and fill it.
#    Running it again replaces the demo content.
.venv\Scripts\python -m stockintel.api.demo_seed          # or: stockintel web demo-seed

# 3. Run the API against the demo database (use the port from step 1)
$env:STOCKINTEL_DATABASE__URL = "postgresql+psycopg://postgres:@127.0.0.1:55299/stockintel_demo"
$env:STOCKINTEL_APP__DATA_ROOT = "data/demo"
.venv\Scripts\stockintel web serve
```

Remove both environment variables (or open a new terminal) to use the real database again.

## Endpoints (all GET unless marked)

| Path | Content |
|---|---|
| `/api/health` | database check |
| `/api/meta` | filter choices (industries, sizes, tiers, pillars, metrics, ...) |
| `/api/home` | newest open flags, top ideas, filings due in 7 days, overdue filings, counts |
| `/api/companies` | screener: `q`, `industry`, `size`, `tier`, `pilot`, `watchlist`, `score_min/max`, `pillar=name:min:max`, `metric=name:min:max`, `flag`, `no_flag`, `cols`, `sort` (`name`, `total_score`, `market_cap`, `score:<pillar>`, `metric:<name>`, ...), `order`, `page`, `page_size` |
| `/api/companies/{isin}` | overview: company, price, 52-week range, scores by pillar, flag counts, latest metrics, latest report |
| `/api/companies/{isin}/prices` `/financials` `/metrics` `/ownership` `/peers` `/management` `/people` `/flags` `/ratings` `/regulatory` `/documents` `/timeline` `/reports` | company tabs |
| POST `/api/companies/{isin}/watchlist` | body `{"watchlist": true/false}`; empty body toggles |
| `/api/calendar` | expected events: `from`, `to`, `status`, `event_type`, `watchlist`, `isin` |
| `/api/filings` | announcements: `type` (`unclassified` = none), `q`, `since`, `watchlist` |
| `/api/flags` | flags with company: `status` (`open`/`closed`/`all`), `severity`, `rule_id`, `q` |
| `/api/reports`, `/api/reports/{id}`, `/api/reports/{id}/file/{md|pdf}` | library, rendered Markdown, file download (paths must stay inside `DATA_ROOT/reports`) |
| `/api/pipeline` | source health, job counts by queue and status, failed jobs, LLM backlog, disk, document parse status |
| `/api/settings` | read-only scoring weights, red-flag rules, universe/storage settings, watchlist |

Notes: "latest metric" = newest `period_end`, then consolidated basis, then TTM > FY > D > Q.
Market cap = latest close x `company.shares_outstanding`. Peers = same `industry_basic`,
else `industry`, else `industry_sector`.

## Tests

```powershell
.venv\Scripts\python -m pytest tests/api -m "db or not db"
```
