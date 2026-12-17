# Stop RIICHI CONSUMER APP
$AppRoot = (Resolve-Path "$PSScriptRoot\..").Path
$PidFile = Join-Path $AppRoot "consumer.pid"
if (Test-Path $PidFile) {
    $p = (Get-Content $PidFile -Raw).Trim()
    if ($p -match '^\d+$') { Stop-Process -Id ([int]$p) -Force -ErrorAction SilentlyContinue }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Write-Output "[RIICHI-CONSUMER-APP] Stopped PID=$p"
}
