# StockIntel on Windows (24x7 on this PC)

The scripts in this folder start and stop the pipeline. Nothing is registered automatically.

| Script | What it does |
|---|---|
| `start-stockintel.ps1` | Starts the embedded database (`stockintel db url`), worker `io` (`stockintel jobs worker --queues io,default --concurrency 4`, which also runs the cron schedule), worker `llm` (`stockintel jobs worker --queues llm --concurrency 1`) and the website (`stockintel web serve`). Hidden windows; logs in `data\logs\`; process ids in `data\run\`. A second start does not start a second copy. |
| `stop-stockintel.ps1` | Stops the workers and the website. `-StopDatabase` also stops the embedded PostgreSQL. |
| `register-logon-task.ps1` | Registers the Task Scheduler task "StockIntel" that runs the start script 1 minute after you log on. |

## One-time setup (you do this)

1. Power plan: never sleep when plugged in (Settings > System > Power).
2. Optional, for the LLM queue: install Ollama for Windows and pull the models in `config/llm.yaml`.
   Without Ollama the LLM jobs wait and retry every 30 minutes; all other jobs run.
3. Register the logon task (in a normal PowerShell window, from the repository folder):

   ```powershell
   powershell -ExecutionPolicy Bypass -File deploy\windows\register-logon-task.ps1
   ```

## Daily use

```powershell
# start now (without logging off and on)
powershell -ExecutionPolicy Bypass -File deploy\windows\start-stockintel.ps1
# stop
powershell -ExecutionPolicy Bypass -File deploy\windows\stop-stockintel.ps1
# queue status and failed jobs
.venv\Scripts\stockintel jobs status
# schedules (IST) and tasks
.venv\Scripts\stockintel jobs tasks
# remove the logon task
Unregister-ScheduledTask -TaskName StockIntel -Confirm:$false
```

## Notes

* Windows has no graceful stop signal for the workers: a stop kills them. Jobs that were running
  are put back in the queue at the next worker start (stalled-job recovery). All jobs are idempotent.
* Backups: `data\backups\stockintel-*.dump` every night at 02:30 (pg_dump, newest 14 kept).
  Restore: `pg_restore --clean -d <url> <file>` (pg_restore.exe is in `.venv\Lib\site-packages\pgserver\pginstall\bin`).
* The first fill of the pilot companies: `.venv\Scripts\stockintel jobs bootstrap --pilot` (runs inline,
  several hours for 50 companies; `--limit N`, `--quarters N` for a short run).
