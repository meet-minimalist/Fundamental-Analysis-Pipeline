<#
.SYNOPSIS
    Register a Windows Task Scheduler task that starts StockIntel when you log on.

.DESCRIPTION
    The task "StockIntel" runs start-stockintel.ps1 at logon of the current user, with a 1-minute
    delay, and restarts it up to 3 times on failure. It runs only while you are logged on (no stored
    password). Run this script yourself, once, in a normal PowerShell window:

        powershell -ExecutionPolicy Bypass -File deploy\windows\register-logon-task.ps1

    Remove the task:  Unregister-ScheduledTask -TaskName StockIntel -Confirm:$false
#>
[CmdletBinding()]
param(
    [string]$TaskName = "StockIntel",
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
)

$script = Join-Path $RepoRoot "deploy\windows\start-stockintel.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`"" `
    -WorkingDirectory $RepoRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$trigger.Delay = "PT1M"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) `
    -ExecutionTimeLimit (New-TimeSpan -Hours 0)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Start the StockIntel pipeline (database, workers, website)" -Force
Write-Host "Task '$TaskName' registered. It starts StockIntel 1 minute after you log on."
