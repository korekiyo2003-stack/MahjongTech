# 编译管理后端的窗口程序，并在桌面建图标。平时改页面只要运行 cloud\deploy.ps1，不用重编这个。
param([switch]$BuildOnly)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if ($env:CARGO_HOME) { $env:Path = "$env:CARGO_HOME\bin;$env:Path" }
if (-not (Get-Command cargo.exe -ErrorAction SilentlyContinue)) {
    throw '找不到 Cargo，请安装 Rust MSVC 工具链并将 cargo.exe 加入 PATH。'
}
$target = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $PSScriptRoot 'target' }
cargo.exe build --locked --release --target-dir $target
if ($LASTEXITCODE) { throw '编译失败' }
$built = Join-Path $target 'release\mahjongtech-admin.exe'
if ($BuildOnly) { $built; return }
$exe = Join-Path $PSScriptRoot 'MahjongAdmin.exe'
if (Get-Process MahjongAdmin -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }) {
    throw "请关闭正在运行的管理后端后再安装。编译结果已生成在 $built"
}
Copy-Item -LiteralPath $built -Destination $exe -Force
& .\install.ps1
