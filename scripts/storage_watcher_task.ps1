<#
Lightweight read-only storage watcher launcher for P14 diagnostics.
Logs strictly under D:\kalshi-inventory-preserve\logs\storage_watcher.
Does NOT restart Kalshi collection, delete files, or alter any protocol.
#>
param(
    [string]$RepoRoot = "C:\dev\Personal\kalshi-edge-lab",
    [string]$LogDir = "D:\kalshi-inventory-preserve\logs\storage_watcher",
    [double]$IntervalSeconds = 60,
    [int]$MaxCycles = 5
)

$ErrorActionPreference = "Continue"
$py = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    exit 1
}

# Only run when D: is mounted so we never fall back to writing on C:
$logDrive = Split-Path -Qualifier $LogDir
if (-not (Test-Path ($logDrive + "\"))) {
    exit 0
}

Set-Location $RepoRoot
& $py -m research.storage.watcher `
    --log-dir $LogDir `
    --interval $IntervalSeconds `
    --max-cycles $MaxCycles
exit $LASTEXITCODE
