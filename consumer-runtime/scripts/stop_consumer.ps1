# Legacy consumer.pid files lack creation time and must never authorize termination.
$ErrorActionPreference = 'Stop'
$DataHome = if ($env:MAHJONGTECH_HOME) { $env:MAHJONGTECH_HOME } else { Join-Path $env:LOCALAPPDATA "MahjongTech\Consumer" }
$OwnFile = Join-Path $DataHome "owned_pids.json"
if (-not (Test-Path -LiteralPath $OwnFile -PathType Leaf)) { return }
$records = Get-Content -LiteralPath $OwnFile -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($rec in @($records)) {
    if ($rec.role -ne 'hud_backend' -or !$rec.exe -or !$rec.created_filetime -or [long]$rec.pid -le 4) { continue }
    $proc = Get-Process -Id ([int]$rec.pid) -ErrorAction SilentlyContinue
    if (!$proc) { continue }
    try {
        # Keep a handle to the inspected process alive throughout the check.
        $null = $proc.Handle
        if ($proc.HasExited -or $proc.StartTime.ToFileTimeUtc() -ne [long]$rec.created_filetime) { continue }
        if (!$proc.MainModule -or $proc.MainModule.FileName -ne $rec.exe) { continue }
        $proc.Kill()
        $null = $proc.WaitForExit(5000)
    } catch {
        Write-Warning "Unable to verify or stop recorded process $($rec.pid)"
    } finally {
        $proc.Dispose()
    }
}
