<#
.SYNOPSIS
  Register (or re-register) KalshiEdgeLab-SportsProspective to the CAS-native v3 runner.

.DESCRIPTION
  Points the existing 5-minute sports capture task at scripts\sports_prospective_task_v3.ps1.
  Does not flip protocol activated flags (collector refuses activated=true).
  Never touches the weather task. Call Enable-ScheduledTask separately after P0 disable/cutover.
#>
param(
    [string]$TaskName = 'KalshiEdgeLab-SportsProspective',
    [switch]$Enable
)

$ErrorActionPreference = 'Stop'
if ($TaskName -like '*Weather*') { throw "refusing to register a weather task from the sports v3 script" }
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Runner = Join-Path $RepoRoot 'scripts\sports_prospective_task_v3.ps1'
$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$PowerShellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

if (-not (Test-Path $Python)) { throw "repo venv interpreter missing: $Python" }
if (-not (Test-Path $Runner)) { throw "runner missing: $Runner" }

$arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Runner`""
$action = New-ScheduledTaskAction -Execute $PowerShellExe -Argument $arguments -WorkingDirectory $RepoRoot
$now = Get-Date
$start = $now.Date.AddMinutes([math]::Ceiling(($now - $now.Date).TotalMinutes / 5) * 5 + 1)
$trigger = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Force `
    -Description 'kalshi-edge-lab: 5-minute sports collector v3 CAS-native (sports_phase2_capture_v3_cas). RESEARCH_ONLY / NO_BET. activated=false; scheduler-side production.' | Out-Null

if ($Enable) {
    # Refuse silent resume after a storage-safety pause without passing admission.
    $pauseFlag = Join-Path $RepoRoot 'data\logs\storage\sports_capture_storage_pause.json'
    if (Test-Path $pauseFlag) {
        throw "refusing -Enable: storage pause flag present at $pauseFlag. Clear via ``python -m research.storage.run admit --clear-pause`` only after free-space health checks pass."
    }
    $admit = & $Python -m research.storage.run admit --purpose 'register-enable'
    if ($LASTEXITCODE -ne 0) {
        throw "refusing -Enable: sports capture admission failed (exit $LASTEXITCODE). Output:`n$admit"
    }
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
    Execute            = $task.Actions[0].Execute
    Arguments          = $task.Actions[0].Arguments
    WorkingDirectory   = $task.Actions[0].WorkingDirectory
    TriggerStart       = $task.Triggers[0].StartBoundary
    RepeatInterval     = $task.Triggers[0].Repetition.Interval
    MultipleInstances  = $task.Settings.MultipleInstances
    NextRunTime        = $info.NextRunTime
    LastRunTime        = $info.LastRunTime
} | Format-List
