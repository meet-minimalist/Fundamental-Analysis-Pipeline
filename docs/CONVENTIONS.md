# Conventions for contributors (people and coding agents)

Read `docs/PLAN.md` first. This file states the rules that keep parallel work safe.

## 1. Hard rules

1. **No Claude / Anthropic in the pipeline.** No Anthropic SDK, no Claude API, no paid LLM API by
   default. Language-model work goes through `stockintel.llm` (local Ollama or another
   OpenAI-compatible server, configured in `config/llm.yaml`).
2. **Numbers come from code, not from the LLM.** Financial values come from XBRL / structured
   sources and deterministic Python. The LLM extracts text facts and writes narrative only.
3. **Evidence rule.** Every LLM-extracted fact carries a verbatim quote and a page number
   (`contracts.Evidence`). A validator checks the quote against the source text.
4. **Polite collection.** Use `stockintel.core.http.HttpClient(source)` for every request.
   No captcha solving, no login-protected pages, no proxy rotation, no fingerprint spoofing,
   obey robots.txt, keep the configured rate limits, no personal data in requests.
   Standard browser-like headers (Accept, Referer) and a session cookie from a public page
   are acceptable. If a site still refuses, report it and use a fallback source.

## 2. File ownership

* Each work package owns the folders named in its brief. Write only there, plus
  `tests/<area>/` and `tests/fixtures/<area>/`.
* **Shared files - only the integrator edits them:** `pyproject.toml`, `uv.lock`,
  `src/stockintel/core/**`, `src/stockintel/cli.py`, `src/stockintel/markets/base.py`,
  `src/stockintel/llm/base.py`, `src/stockintel/jobs/app.py`, all `__init__.py` files that
  already exist, `config/**`, `migrations/**`, `tests/conftest.py`, `docker-compose.yml`,
  `Dockerfile`, `README.md`, `docs/PLAN.md`, this file.
* Need a change in a shared file (new dependency, new table column, new config key, new
  repository function, new contract field)? Do not edit it. List the exact change in your
  final report under **"Shared-file requests"**. Work around it locally until then
  (for example, a local constant with a `TODO(shared)` comment).
* Do not run `uv add`, `uv sync`, `pip install` or any git command that changes state
  (commit, checkout, reset, stash, branch). Read-only git commands are fine.

## 3. Code

* Python 3.12, type hints, `from __future__ import annotations`, ruff (line length 110).
* Logging: `from stockintel.core.logging import get_logger; log = get_logger(__name__)`.
* Paths: `stockintel.core.storage.Storage` and `get_settings().data_root`. Module-specific
  working folders go under `DATA_ROOT/<module>/`.
* Adapters and extractors **return contract records** (`stockintel.core.contracts`) and do
  not write to the database. Persistence uses `stockintel.core.repository` (shared).
  A module may have a small `loader.py` / `service.py` that calls repository functions.
* CLI: put commands in your own `cli.py` with `app = typer.Typer()`. The main CLI mounts it
  (names listed in `src/stockintel/cli.py`).
* Fiscal periods: `stockintel.core.periods` (Indian April-March year by default).
* Write plain, simple English in docstrings and messages.

## 4. Tests

* Run: `.venv/Scripts/python -m pytest tests/<area>` (Windows) - do not use `uv run`
  (it can try to sync the environment while other work runs).
* Default test run must work offline: save small real samples (trim them) under
  `tests/fixtures/<area>/` and test parsers against them.
* Mark tests that call live websites `@pytest.mark.network`, tests that need PostgreSQL
  `@pytest.mark.db` (use the `db_session` fixture; it rolls back), tests that need a running
  local LLM `@pytest.mark.llm`.
* The embedded database is shared by parallel work: in db tests use ISINs that start with
  your area tag (for example `INE0XBRL0001`) so tests do not collide.

## 5. Final report of a work package

1. What was built (files, public functions, CLI commands).
2. Test results (command + pass/fail counts) and what was verified against live sources.
3. Shared-file requests (exact diffs or descriptions).
4. Known gaps, source problems (blocked sites, format changes), and next steps.
