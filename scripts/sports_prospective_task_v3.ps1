<#
.SYNOPSIS
  Task Scheduler action for the 5-minute CAS-native sports collector (v3).

.DESCRIPTION
  - Runs this repo's .venv\Scripts\python.exe from the repo root and refuses any other interpreter.
  - Enforces scheduler-side free-space admission (20 GiB reserve + predicted growth) before capture.
  - Invokes `python -m research.sports.ops.collector_v3 cycle --purpose scheduled` only when admitted.
  - Shares data\logs\sports\cycle.lock with v2 settle and manual capture/settle.
  - Logs wrapper lines to data\logs\sports\v3\task_YYYY-MM-DD.log (UTC).
  - Protocol/ops manifests remain activated=false; production enablement is scheduler-side only.
  - Independent of the weather task. Does not invoke the v2 collector.
  - Exit 20/21 = admission refusal (skipped window); does not start capture.
#>
$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$LogDir = Join-Path $RepoRoot 'data\logs\sports\v3'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Log = Join-Path $LogDir ('task_' + (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd') + '.log')

function Write-Log([string]$Message) {
    $line = '{0} [pid {1}] {2}' -f (Get-Date).ToUniversalTime().ToString('o'), $PID, $Message
    Add-Content -Path $Log -Value $line -Encoding UTF8
}

$exitCode = 1
try {
    Write-Log "v3 task start; repo=$RepoRoot"
    if (-not (Test-Path $Python)) {
        Write-Log "ERROR: repo venv interpreter missing: $Python"
        exit 10
    }
    $prefix = (& $Python -c "import sys; print(sys.prefix)").Trim()
    $expected = (Resolve-Path (Join-Path $RepoRoot '.venv')).Path
    if ($prefix.TrimEnd('\') -ine $expected.TrimEnd('\')) {
        Write-Log "ERROR: interpreter sys.prefix '$prefix' is not the repo venv '$expected'"
        exit 11
    }

    # Scheduler-side storage admission (outside frozen v3 ops hashes).
    # Exit codes: 0=allow, 4=critical, 20=insufficient reserve, 21=pause flag.
    $admitOut = Join-Path $LogDir ('.admit_' + (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssfffZ') + '.out')
    $admitErr = Join-Path $LogDir ('.admit_' + (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssfffZ') + '.err')
    $admitProc = Start-Process -FilePath $Python `
        -ArgumentList @('-m', 'research.storage.run', 'admit', '--purpose', 'scheduled', '--record-skip', '--set-pause') `
        -WorkingDirectory $RepoRoot -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $admitOut -RedirectStandardError $admitErr
    $admitCode = $admitProc.ExitCode
    if (Test-Path $admitErr) {
        Get-Content -Path $admitErr -Encoding UTF8 | Where-Object { $_.Trim() } | ForEach-Object { Write-Log ("  admit stderr: " + $_) }
        Remove-Item $admitErr -Force
    }
    if (Test-Path $admitOut) {
        $admitText = Get-Content -Path $admitOut -Raw -Encoding UTF8
        if ($admitText) {
            foreach ($line in ($admitText -split "`n")) {
                if ($line.Trim()) { Write-Log ("  admit: " + $line.TrimEnd()) }
            }
        }
        Remove-Item $admitOut -Force
    }
    if ($admitCode -ne 0) {
        Write-Log "ADMISSION REFUSED exit=$admitCode; skipping capture (window recorded as skip, not success)"
        if ($admitCode -eq 4 -or $admitCode -eq 20 -or $admitCode -eq 21) {
            # Keep the task enabled state unchanged; pause flag blocks silent resume.
            exit $admitCode
        }
        exit 20
    }
    Write-Log "admission ok; starting collector_v3 cycle"

    $stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssfffZ')
    $out = Join-Path $LogDir ".task_$stamp.out"
    $err = Join-Path $LogDir ".task_$stamp.err"
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUTF8 = '1'
    $proc = Start-Process -FilePath $Python `
        -ArgumentList @('-m', 'research.sports.ops.collector_v3', 'cycle', '--purpose', 'scheduled') `
        -WorkingDirectory $RepoRoot -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $out -RedirectStandardError $err
    $exitCode = $proc.ExitCode
    if (Test-Path $err) {
        Get-Content -Path $err -Encoding UTF8 | Where-Object { $_.Trim() } | ForEach-Object { Write-Log ("  stderr: " + $_) }
        Remove-Item $err -Force
    }
    if (Test-Path $out) { Remove-Item $out -Force }
} catch {
    Write-Log ("ERROR: " + $_.Exception.Message)
    $exitCode = 12
} finally {
    Write-Log "v3 task end (exit $exitCode)"
}
exit $exitCode
