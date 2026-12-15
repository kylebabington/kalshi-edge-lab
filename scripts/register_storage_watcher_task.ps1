<#
Register or remove the read-only diagnostic scheduled task KalshiEdgeLab-StorageWatcher.
Polls every 60 seconds (5 cycles per 5-minute scheduled wake; lock-guarded and restart-safe).
Logs strictly under D:\kalshi-inventory-preserve\logs\storage_watcher.
Does NOT touch KalshiEdgeLab-SportsProspective or any production research protocol.
#>
param(
    [string]$TaskName = "KalshiEdgeLab-StorageWatcher",
    [string]$RepoRoot = "C:\dev\Personal\kalshi-edge-lab",
    [string]$LogDir = "D:\kalshi-inventory-preserve\logs\storage_watcher",
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Unregistered $TaskName"
    exit 0
}

$scriptPath = Join-Path $RepoRoot "scripts\storage_watcher_task.ps1"
if (-not (Test-Path $scriptPath)) {
    throw "Launcher not found: $scriptPath"
}

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$scriptPath`" -RepoRoot `"$RepoRoot`" -LogDir `"$LogDir`" -IntervalSeconds 60 -MaxCycles 5"

$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 5) `
    -RepetitionDuration (New-TimeSpan -Days 3650)

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Read-only 60s Windows storage watcher (P14 forensics; logs strictly under D:)." `
    -Force | Out-Null

Write-Host "Registered diagnostic task: $TaskName"
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName,State | Format-List
