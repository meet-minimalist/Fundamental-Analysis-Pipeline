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
