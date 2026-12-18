# Stop ONLY processes owned by MahjongTech Consumer (never kills unrelated user apps or WSL)
$ErrorActionPreference = 'SilentlyContinue'
$AppRoot = (Resolve-Path "$PSScriptRoot\..").Path
$DataHome = if ($env:MAHJONGTECH_HOME) { $env:MAHJONGTECH_HOME } else { Join-Path $env:LOCALAPPDATA "MahjongTech\Consumer" }

$OwnFile = Join-Path $DataHome "owned_pids.json"
$PidFile = Join-Path $AppRoot "consumer.pid"

function Stop-OwnedPid {
    param([int]$TargetPid, [string]$ExpectedExe)
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    if (-not $proc) { return $false }
    $actualPath = $null
    try { $actualPath = $proc.MainModule.FileName } catch {}
    if ($ExpectedExe -and $actualPath -and ($actualPath.ToLowerInvariant() -ne $ExpectedExe.ToLowerInvariant())) {
        Write-Output "[MahjongTech] Skip PID=$TargetPid (identity mismatch: $actualPath)"
        return $false
    }
    Stop-Process -Id $TargetPid -Force -ErrorAction SilentlyContinue
    Write-Output "[MahjongTech] Stopped owned PID=$TargetPid"
    return $true
}

if (Test-Path $OwnFile) {
    $records = Get-Content $OwnFile -Raw | ConvertFrom-Json
    foreach ($rec in @($records)) {
        if ($rec.pid) { Stop-OwnedPid -TargetPid ([int]$rec.pid) -ExpectedExe ([string]$rec.exe) | Out-Null }
    }
    Remove-Item $OwnFile -Force -ErrorAction SilentlyContinue
}

if (Test-Path $PidFile) {
    $p = (Get-Content $PidFile -Raw).Trim()
    if ($p -match '^\d+$') { Stop-OwnedPid -TargetPid ([int]$p) -ExpectedExe "" | Out-Null }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}
