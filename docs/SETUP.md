# Setup

## Pilot on Windows (current)

1. Python packages:
   ```powershell
   python -m pip install --user uv
   python -m uv sync --all-extras --group dev
   ```
2. Database (embedded PostgreSQL 16 + pgvector, data in `data/pgdata`, no Docker):
   ```powershell
   .venv\Scripts\stockintel db upgrade
   .venv\Scripts\stockintel db load-universe
   ```
3. Local LLM: install Ollama for Windows from ollama.com, then pull the models in `config/llm.yaml`:
   ```powershell
   ollama pull qwen3:4b
   ollama pull bge-m3
   ollama pull gemma3:4b
   ```
4. Tests: `.venv\Scripts\python -m pytest` (add `-m db`, `-m network` or `-m llm` for the other groups).

## Production-style (WSL2 / Linux VM / Raspberry Pi 5)

`docker compose up -d postgres searxng`, set `STOCKINTEL_DATABASE__URL` in `.env`, then
`docker compose --profile app up -d`. See comments in `docker-compose.yml`.

## Website

```powershell
cd web; npm install; npm run build; cd ..
.venv\Scripts\stockintel web serve
```
Open http://127.0.0.1:8000. Demo data for UI work: see `src/stockintel/api/README.md`.

## Known local issue

On this PC the DNS resolver times out for www.sebi.gov.in, so SEBI orders are not collected yet.

## Power settings for 24x7 (laptop)

This laptop uses Windows Modern Standby. When it is idle, Windows goes to standby and turns the
network off, so downloads stop (seen during the pilot run: pauses of about 17 minutes).

- The worker and `jobs bootstrap` ask Windows not to sleep on idle while they run
  (`app.keep_awake` in `config/settings.yaml`). This changes no system setting.
- For true 24x7, also set the power plan: never sleep and never hibernate when plugged in.
  The screen can still turn off.

```powershell
powercfg /change standby-timeout-ac 0
```
```powershell
powercfg /change hibernate-timeout-ac 0
```
- Keep the laptop on the charger. In Settings > System > Power, set "When I close the lid" to
  "Do nothing" if the lid stays closed.
