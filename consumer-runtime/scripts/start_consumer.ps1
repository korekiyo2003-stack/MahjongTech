# Source-only callers always start the HUD. The double-click entry may prefer a matching desktop release.
[CmdletBinding(DefaultParameterSetName='Backend')]
param(
    [ValidateRange(1024,65535)][int]$Port = 8780,
    [ValidateRange(1024,65535)][int]$RelayPort = 7878,
    [Parameter(ParameterSetName='Check')][switch]$CheckOnly,
    [Parameter(ParameterSetName='Desktop')][switch]$PreferDesktop
)

$ErrorActionPreference = 'Stop'
$AppRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path
$Project = Split-Path -Parent $AppRoot
. "$PSScriptRoot\python-tools.ps1"
if ($PreferDesktop) {
    $desktop = Find-ConsumerDesktop $Project
    if ($desktop) {
        # This is the interactive application explicitly requested by the double-click launcher.
        Start-Process -FilePath $desktop -WorkingDirectory (Split-Path -Parent $desktop)
        return
    }
    Write-Host '未找到与当前源码匹配的桌面程序，将启动本地 HUD 后端。若需使用旧版，请手动选择 release 里的程序。'
}

$DataHome = if ($env:MAHJONGTECH_HOME) { $env:MAHJONGTECH_HOME } else { Join-Path $env:LOCALAPPDATA 'MahjongTech\Consumer' }
$Candidates = @((Join-Path $DataHome 'runtime\python.exe')) + @(Get-PythonCandidates)
$Py = $Candidates | Select-Object -Unique | Where-Object { Test-ConsumerPython $_ } | Select-Object -First 1
if (!$Py) {
    [Console]::Error.WriteLine('未找到 CPython 3.12 x64。请按 README 准备 Python 和后端依赖，或将 MAHJONGTECH_PYTHON 指向已有的 python.exe。')
    exit 2
}
$Deploy = Join-Path $PSScriptRoot 'deploy_consumer_env.py'
$Action = if ($CheckOnly) { 'check' } else { 'up' }
$oldCandidates = $env:MT_PYTHON_CANDIDATES
try {
    $env:MT_PYTHON_CANDIDATES = $Candidates -join ';'
    & $Py -I -B -X utf8 $Deploy $Action --port $Port --relay-port $RelayPort
    $code = $LASTEXITCODE
} finally {
    $env:MT_PYTHON_CANDIDATES = $oldCandidates
}
exit $code
