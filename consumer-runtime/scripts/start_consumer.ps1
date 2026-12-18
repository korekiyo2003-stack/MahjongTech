# Portable MahjongTech Consumer Backend Launcher (zero hardcoded developer paths)
param(
    [int]$Port = 8780,
    [int]$RelayPort = 7878
)

$ErrorActionPreference = 'Stop'
$AppRoot = (Resolve-Path "$PSScriptRoot\..").Path
$DataHome = if ($env:MAHJONGTECH_HOME) { $env:MAHJONGTECH_HOME } else { Join-Path $env:LOCALAPPDATA "MahjongTech\Consumer" }

$Candidates = @(
    (Join-Path $DataHome "runtime\python.exe"),
    (Join-Path $AppRoot ".venv\Scripts\python.exe")
)
$Py = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Py) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $Py = $cmd.Source }
}
if (-not $Py) {
    Write-Error "未找到可用 Python。请直接打开「麻将科技.exe」，在「环境管理中心」一键安装独立 Python 3.12 环境。"
    exit 2
}

$Deploy = Join-Path $PSScriptRoot "deploy_consumer_env.py"
& $Py $Deploy up --port $Port --relay-port $RelayPort
exit $LASTEXITCODE
