<#
.SYNOPSIS
    Stop the StockIntel workers and website (started by start-stockintel.ps1).

.DESCRIPTION
    Stops the processes whose ids are in <repo>\data\run\*.pid. Jobs that were running are put back
    in the queue when a worker starts again (stalled-job recovery). All jobs are idempotent.
    With -StopDatabase the embedded PostgreSQL is stopped too (pg_ctl stop, fast mode).

.PARAMETER RepoRoot
    Repository folder. Default: two folders above this script.
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
    [switch]$StopDatabase
)

$runDir = Join-Path $RepoRoot "data\run"
foreach ($name in @("web", "worker-llm", "worker-io")) {
    $pidFile = Join-Path $runDir "$name.pid"
    if (-not (Test-Path $pidFile)) { continue }
    $procId = [int](Get-Content $pidFile -TotalCount 1)
    $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if ($null -ne $proc -and $proc.ProcessName -like "stockintel*") {
        # stop the child python process too (the .exe launcher starts python)
        Get-CimInstance Win32_Process -Filter "ParentProcessId = $procId" -ErrorAction SilentlyContinue |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force -Confirm:$false -ErrorAction SilentlyContinue }
        Stop-Process -Id $procId -Force -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "$name stopped (pid $procId)"
    }
    Remove-Item $pidFile -Force -Confirm:$false
}

if ($StopDatabase) {
    $pgCtl = Join-Path $RepoRoot ".venv\Lib\site-packages\pgserver\pginstall\bin\pg_ctl.exe"
    $pgData = Join-Path $RepoRoot "data\pgdata"
    if ((Test-Path $pgCtl) -and (Test-Path $pgData)) {
        & $pgCtl stop -D $pgData -m fast
    } else {
        Write-Host "pg_ctl or data\pgdata not found; database not stopped"
    }
}
