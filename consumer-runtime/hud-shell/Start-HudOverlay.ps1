<#
.SYNOPSIS
  Manual launcher for RiichiHudOverlay (480x900 borderless topmost HUD floating shell).
  Does NOT configure auto-start on boot; manual invocation only.
#>
param(
    [string]$Url = "http://127.0.0.1:8780/hud/",
    [switch]$Smoke
)

$ShellDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PackagedExe = Join-Path $ShellDir "release\RiichiHudOverlay-win32-x64\RiichiHudOverlay.exe"
$ElectronExe = Join-Path $ShellDir 'node_modules\electron\dist\electron.exe'
if ($env:MAHJONGTECH_ELECTRON) {
    if (![IO.Path]::IsPathRooted($env:MAHJONGTECH_ELECTRON)) { throw 'Use an absolute path to electron.exe' }
    $ElectronExe = $env:MAHJONGTECH_ELECTRON
}

$extra = @("--url=$Url")
if ($Smoke) { $extra += "--smoke" }

if (Test-Path $PackagedExe) {
    if ($Smoke) {
        & $PackagedExe @extra
        exit $LASTEXITCODE
    }
    Start-Process -FilePath $PackagedExe -ArgumentList $extra
    Write-Host "[HUD] Launched packaged overlay: $PackagedExe ($Url)"
} elseif (Test-Path -LiteralPath $ElectronExe -PathType Leaf) {
    $args = @($ShellDir) + $extra
    if ($Smoke) {
        & $ElectronExe @args
        exit $LASTEXITCODE
    }
    Start-Process -FilePath $ElectronExe -ArgumentList $args
    Write-Host "[HUD] Launched Electron overlay: $ElectronExe ($Url)"
} else {
    Write-Error "Neither packaged RiichiHudOverlay.exe nor local electron.exe found."
    exit 1
}
