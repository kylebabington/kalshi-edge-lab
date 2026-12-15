<#
P15 Priority 5 — Post-Restart Verification Script (Read-Only).
Run after restarting Windows to compare actual C: free space, pagefile allocation,
committed memory, scheduled tasks, storage admission, and storage watcher health
against the pre-restart P15 baseline (C: free 1.993 GiB, pagefile 42.708 GiB).
Does NOT resume sports capture or delete anything.
#>
param(
    [string]$RepoRoot = "C:\dev\Personal\kalshi-edge-lab",
    [string]$OutPath = "D:\kalshi-inventory-preserve\logs\p15\post_reboot_verification.json"
)

$ErrorActionPreference = "Continue"
$py = Join-Path $RepoRoot ".venv\Scripts\python.exe"

Write-Host "=== P15 POST-RESTART VERIFICATION ===" -ForegroundColor Cyan

# 1. C: and D: free space
$drvC = Get-PSDrive C
$drvD = Get-PSDrive D -EA SilentlyContinue
$cFreeGiB = [math]::Round($drvC.Free / 1GB, 3)
$dFreeGiB = if ($drvD) { [math]::Round($drvD.Free / 1GB, 3) } else { $null }
Write-Host ("C: free = {0} GiB ({1} bytes)" -f $cFreeGiB, $drvC.Free)
Write-Host ("D: free = {0} GiB" -f $dFreeGiB)

# 2. Boot time & pagefile allocation/usage
$os = Get-CimInstance Win32_OperatingSystem
$cs = Get-CimInstance Win32_ComputerSystem
$pfWmi = @(Get-CimInstance Win32_PageFileUsage | Select-Object Name,AllocatedBaseSize,CurrentUsage,PeakUsage)
$pfStat = Get-Item C:\pagefile.sys -Force -EA SilentlyContinue
$pfGiB = if ($pfStat) { [math]::Round($pfStat.Length / 1GB, 3) } else { $null }
$pfDeltaVsPre = if ($null -ne $pfGiB) { [math]::Round($pfGiB - 42.708, 3) } else { $null }

Write-Host ("LastBootUpTime UTC : {0}" -f $os.LastBootUpTime.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ"))
Write-Host ("Pagefile stat      : {0} GiB (delta vs pre-restart 42.708 GiB: {1} GiB)" -f $pfGiB, $pfDeltaVsPre)
$pfWmi | Format-Table -AutoSize

# 3. RAM & committed memory
$ramTotalGiB = [math]::Round(($os.TotalVisibleMemorySize * 1KB) / 1GB, 3)
$ramAvailGiB = [math]::Round(($os.FreePhysicalMemory * 1KB) / 1GB, 3)
$virtTotalGiB = [math]::Round(($os.TotalVirtualMemorySize * 1KB) / 1GB, 3)
$virtFreeGiB = [math]::Round(($os.FreeVirtualMemory * 1KB) / 1GB, 3)
$commitUsedGiB = [math]::Round($virtTotalGiB - $virtFreeGiB, 3)
Write-Host ("RAM: {0} GiB avail / {1} GiB total | Commit used: {2} GiB / limit {3} GiB" -f $ramAvailGiB, $ramTotalGiB, $commitUsedGiB, $virtTotalGiB)

# 4. Scheduled tasks
Write-Host "`n=== Scheduled Tasks ===" -ForegroundColor Cyan
$tasks = @(Get-ScheduledTask -TaskName "KalshiEdgeLab-*" -EA SilentlyContinue | ForEach-Object {
    $info = Get-ScheduledTaskInfo -TaskName $_.TaskName -EA SilentlyContinue
    [pscustomobject]@{
        TaskName       = $_.TaskName
        State          = [string]$_.State
        Enabled        = [bool]$_.Settings.Enabled
        LastRunUtc     = if ($info -and $info.LastRunTime.Year -gt 1999) { $info.LastRunTime.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ") } else { $null }
        LastTaskResult = if ($info) { $info.LastTaskResult } else { $null }
    }
})
$tasks | Format-Table -AutoSize

# 5. Kalshi storage admission check (read-only; sports remains paused until explicit operator resume)
Write-Host "`n=== Kalshi Storage Admission Check ===" -ForegroundColor Cyan
Set-Location $RepoRoot
$admitJson = & $py -m research.storage.run admit
$admitRc = $LASTEXITCODE
Write-Host $admitJson
Write-Host ("admit exit code: {0}" -f $admitRc)

# 6. Storage watcher status + fresh sample
Write-Host "`n=== Storage Watcher Check ===" -ForegroundColor Cyan
& $py -m research.storage.watcher --once | Out-Null
$latestWatcher = "D:\kalshi-inventory-preserve\logs\storage_watcher\latest.json"
$watcherMeta = if (Test-Path $latestWatcher) { Get-Content $latestWatcher -Raw | ConvertFrom-Json } else { $null }
if ($watcherMeta) {
    Write-Host ("Watcher latest sample UTC: {0} | C: free: {1} GiB" -f $watcherMeta.ts_utc, $watcherMeta.volumes.'C:'.free_gib)
}

# Save verification artifact on D:
$outDir = Split-Path -Parent $OutPath
if (Test-Path (Split-Path -Qualifier $OutPath)) {
    New-Item -ItemType Directory -Force -Path $outDir | Out-Null
    $summary = [ordered]@{
        verified_at_utc                = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        last_boot_utc                  = $os.LastBootUpTime.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        pre_restart_baseline           = @{ c_free_gib = 1.663; pagefile_gib = 42.708; commit_used_gib = 46.095 }
        post_restart                   = @{
            c_free_bytes       = $drvC.Free
            c_free_gib         = $cFreeGiB
            d_free_gib         = $dFreeGiB
            pagefile_gib       = $pfGiB
            pagefile_delta_gib = $pfDeltaVsPre
            c_free_delta_gib   = [math]::Round($cFreeGiB - 1.663, 3)
            ram_avail_gib      = $ramAvailGiB
            commit_used_gib    = $commitUsedGiB
            commit_limit_gib   = $virtTotalGiB
            auto_pagefile      = [bool]$cs.AutomaticManagedPagefile
            pagefile_wmi       = $pfWmi
        }
        tasks                          = $tasks
        admit_exit_code                = $admitRc
        watcher_latest_ts_utc          = if ($watcherMeta) { $watcherMeta.ts_utc } else { $null }
    }
    $summary | ConvertTo-Json -Depth 6 | Set-Content -Path $OutPath -Encoding UTF8
    Write-Host ("Saved verification report: {0}" -f $OutPath) -ForegroundColor Green
}
