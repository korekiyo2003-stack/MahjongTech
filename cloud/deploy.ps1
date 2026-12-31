# 部署登录服务和管理页。改了 src\ 里的文件后运行一次就行，用户名单不受影响。
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if ($env:NODE_HOME) { $env:Path = "$env:NODE_HOME;$env:Path" }
if (-not (Get-Command node.exe -ErrorAction SilentlyContinue) -or [version](& node.exe -p "process.versions.node") -lt [version]'22.19.0') {
    throw '部署需要 Node.js 22.19.0 或更高版本。请安装后加入 PATH，或设置 NODE_HOME。'
}
if ($args[0] -ne 'keys' -and -not (Test-Path -LiteralPath 'node_modules\wrangler\bin\wrangler.js')) {
    if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw '找不到 npm，请检查 Node.js 安装。' }
    npm.cmd ci
    if ($LASTEXITCODE) { throw '云端依赖安装失败' }
}
node.exe deploy.mjs @args
exit $LASTEXITCODE
