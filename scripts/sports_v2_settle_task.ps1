<#
.SYNOPSIS
  Hourly outstanding sports_phase2_capture_v2 settlement (no new v2 capture).

.DESCRIPTION
  - Runs after v3 cutover so pending v2 WINDOW_CAPTURE records keep settling.
  - Invokes `python -m research.sports.scoring.run settle` under the shared sports lock.
  - Does not invoke research.sports.ops.collector (no new v2 evidence writes).
  - Independent of Phase 7 weather. Logs to data\logs\sports\v2_settle_task_YYYY-MM-DD.log.
#>
$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$LogDir = Join-Path $RepoRoot 'data\logs\sports'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Log = Join-Path $LogDir ('v2_settle_task_' + (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd') + '.log')

function Write-Log([string]$Message) {
    $line = '{0} [pid {1}] {2}' -f (Get-Date).ToUniversalTime().ToString('o'), $PID, $Message
    Add-Content -Path $Log -Value $line -Encoding UTF8
}

$exitCode = 1
try {
    Write-Log "v2 settle task start; repo=$RepoRoot"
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
    $stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssfffZ')
    $out = Join-Path $LogDir ".v2_settle_$stamp.out"
    $err = Join-Path $LogDir ".v2_settle_$stamp.err"
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUTF8 = '1'
    $proc = Start-Process -FilePath $Python `
        -ArgumentList @('-m', 'research.sports.scoring.run', 'settle') `
        -WorkingDirectory $RepoRoot -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $out -RedirectStandardError $err
    $exitCode = $proc.ExitCode
    if (Test-Path $err) {
        Get-Content -Path $err -Encoding UTF8 | Where-Object { $_.Trim() } | ForEach-Object { Write-Log ("  stderr: " + $_) }
        Remove-Item $err -Force
    }
    if (Test-Path $out) {
        Get-Content -Path $out -Encoding UTF8 | Where-Object { $_.Trim() } | ForEach-Object { Write-Log ("  stdout: " + $_) }
        Remove-Item $out -Force
    }
} catch {
    Write-Log ("ERROR: " + $_.Exception.Message)
    $exitCode = 12
} finally {
    Write-Log "v2 settle task end (exit $exitCode)"
}
exit $exitCode
