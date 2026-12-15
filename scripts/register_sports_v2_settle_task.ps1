<#
.SYNOPSIS
  Register KalshiEdgeLab-SportsV2Settle for outstanding v2 settlement after v3 cutover.

.DESCRIPTION
  Hourly settle-only task. Never starts v2 capture. Never touches weather.
#>
param(
    [string]$TaskName = 'KalshiEdgeLab-SportsV2Settle',
    [switch]$Enable
)

$ErrorActionPreference = 'Stop'
if ($TaskName -like '*Weather*') { throw "refusing to register a weather task from the v2 settle script" }
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Runner = Join-Path $RepoRoot 'scripts\sports_v2_settle_task.ps1'
$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$PowerShellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

if (-not (Test-Path $Python)) { throw "repo venv interpreter missing: $Python" }
if (-not (Test-Path $Runner)) { throw "runner missing: $Runner" }

$arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Runner`""
$action = New-ScheduledTaskAction -Execute $PowerShellExe -Argument $arguments -WorkingDirectory $RepoRoot
$now = Get-Date
$start = $now.Date.AddMinutes([math]::Ceiling(($now - $now.Date).TotalMinutes / 60) * 60 + 5)
$trigger = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Hours 1)
$settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Force `
    -Description 'kalshi-edge-lab: hourly outstanding sports_phase2_capture_v2 settlement only (no capture). RESEARCH_ONLY / NO_BET.' | Out-Null

if ($Enable) {
    Enable-ScheduledTask -TaskName $TaskName | Out-Null
} else {
    Disable-ScheduledTask -TaskName $TaskName | Out-Null
}

$task = Get-ScheduledTask -TaskName $TaskName
$info = Get-ScheduledTaskInfo -TaskName $TaskName
[pscustomobject]@{
    TaskName           = $task.TaskName
    State              = $task.State
    Enabled            = $task.Settings.Enabled
    Arguments          = $task.Actions[0].Arguments
    RepeatInterval     = $task.Triggers[0].Repetition.Interval
    NextRunTime        = $info.NextRunTime
} | Format-List
