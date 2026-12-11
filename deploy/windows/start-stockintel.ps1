<#
.SYNOPSIS
    Start the StockIntel pipeline: embedded database, two job workers and the website.

.DESCRIPTION
    1. `stockintel db url` starts the embedded PostgreSQL (it keeps running in the background).
    2. Worker "io"  : stockintel jobs worker --queues io,default --concurrency 4   (also runs the cron schedule)
    3. Worker "llm" : stockintel jobs worker --queues llm --concurrency 1
    4. Website      : stockintel web serve
    Each process runs hidden; output goes to <repo>\data\logs\<name>.log. Process ids are kept in
    <repo>\data\run\<name>.pid, so a second start does not start a second copy.
    Run stop-stockintel.ps1 to stop them.

.PARAMETER RepoRoot
    Repository folder. Default: two folders above this script.

.PARAMETER NoWeb
    Do not start the website.
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
    [switch]$NoWeb
)

$ErrorActionPreference = "Stop"
$exe = Join-Path $RepoRoot ".venv\Scripts\stockintel.exe"
if (-not (Test-Path $exe)) { throw "stockintel.exe not found: $exe (create the virtual environment first)" }

$logDir = Join-Path $RepoRoot "data\logs"
$runDir = Join-Path $RepoRoot "data\run"
New-Item -ItemType Directory -Force -Path $logDir, $runDir | Out-Null
$env:PYTHONIOENCODING = "utf-8"

function Write-Log([string]$text) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $text
    Write-Host $line
    Add-Content -Path (Join-Path $logDir "start.log") -Value $line
}

function Test-Running([string]$name) {
    $pidFile = Join-Path $runDir "$name.pid"
    if (-not (Test-Path $pidFile)) { return $false }
    $procId = [int](Get-Content $pidFile -TotalCount 1)
    $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
    return ($null -ne $proc -and $proc.ProcessName -like "stockintel*")
}

function Start-Part([string]$name, [string[]]$arguments) {
    if (Test-Running $name) {
        Write-Log "$name is already running"
        return
    }
    $out = Join-Path $logDir "$name.log"
    $err = Join-Path $logDir "$name.err.log"
    $proc = Start-Process -FilePath $exe -ArgumentList $arguments -WorkingDirectory $RepoRoot `
        -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
    Set-Content -Path (Join-Path $runDir "$name.pid") -Value $proc.Id
    Write-Log "$name started (pid $($proc.Id)): stockintel $($arguments -join ' ')"
}

# 1. Database (embedded PostgreSQL starts on first use and stays up).
Write-Log "Starting the database ..."
$dbUrl = & $exe db url 2>&1
if ($LASTEXITCODE -ne 0) { throw "Database did not start: $dbUrl" }
Write-Log "Database is up."

# 2.-4. Workers and website.
Start-Part "worker-io" @("jobs", "worker", "--queues", "io,default", "--concurrency", "4")
Start-Part "worker-llm" @("jobs", "worker", "--queues", "llm", "--concurrency", "1")
if (-not $NoWeb) {
    Start-Part "web" @("web", "serve")
}
Write-Log "StockIntel started. Logs: $logDir"
