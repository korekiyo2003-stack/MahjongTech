# 部署登录服务和管理页。改了 src\ 里的文件后运行一次就行，用户名单不受影响。
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:Path = "D:\Programs\node-temp\node-v26.13.0-win-x64;$env:Path"
if (-not (Test-Path node_modules)) { npm install }
node deploy.mjs @args
exit $LASTEXITCODE
