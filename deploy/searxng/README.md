# SearXNG (local metasearch) for third-party research

StockIntel searches for public broker and industry reports through a local SearXNG instance
(`stockintel.thirdparty`). Without it, `stockintel thirdparty discover` reports `unavailable`
and the rest of the pipeline works as before.

## Start

Needs Docker (on this PC: Docker Engine in WSL Ubuntu).

1. Put a random secret in `deploy/searxng/settings.yml` (`server.secret_key`):
   `python -c "import secrets; print(secrets.token_hex(32))"`
2. From the repository root:

   ```
   docker compose up -d searxng
   ```

3. Check: `stockintel thirdparty ping` should print `SearXNG: ok`
   (or open http://127.0.0.1:8888/search?q=test&format=json).

The service listens on `127.0.0.1:8888` only (see `docker-compose.yml`), which matches
`config/sources.yaml` -> `searxng.base_url`.

## Notes

* `search.formats` must contain `json`; otherwise SearXNG answers HTTP 403 to API calls.
* The limiter is off because the instance is private and local. Do not expose the port.
* Discovery keeps only PDF links on the allow-listed domains in
  `src/stockintel/thirdparty/discovery.py` and never opens login or subscription pages.
* Downloaded reports stay private (DATA_ROOT); reports show only short summaries.
