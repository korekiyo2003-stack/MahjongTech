# 编译管理后端的窗口程序，并在桌面建图标。平时改页面只要运行 cloud\deploy.ps1，不用重编这个。
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:Path = "D:\AImajon\.cache\cargo-win\bin;$env:Path"
$env:RUSTUP_HOME = 'D:\AImajon\.cache\rustup-win'
$env:CARGO_HOME = 'D:\AImajon\.cache\cargo-win'
$env:MT_PYTHON = 'D:\Programs\Python312\pythonw.exe'
$target = 'D:\AImajon\.cache\mahjong-admin-target'
cargo build --release --target-dir $target
if ($LASTEXITCODE) { throw '编译失败' }
$exe = Join-Path $PSScriptRoot 'MahjongAdmin.exe'
Get-Process MahjongAdmin -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep 1
Copy-Item "$target\release\mahjongtech-admin.exe" $exe -Force
& .\install.ps1
