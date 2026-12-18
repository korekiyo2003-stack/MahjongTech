# 编译消费端，成品放到 ..\release\消费端 <版本>\麻将科技.exe，单个文件，直接发给用户就能用。
# 唯一版本源：package.json（Cargo.toml 必须一致；tauri.conf.json 自动引用 package.json；末尾校验 EXE 属性与 MTSEAL1 一致）。
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:Path = "D:\AImajon\.cache\cargo-win\bin;D:\Programs\node-temp\node-v26.13.0-win-x64;$env:Path"
$env:RUSTUP_HOME = 'D:\AImajon\.cache\rustup-win'
$env:CARGO_HOME = 'D:\AImajon\.cache\cargo-win'
# 把 C 运行库编进 exe，用户电脑不用另装 VC++ 运行库
$env:RUSTFLAGS = '-C target-feature=+crt-static'

$version = (Get-Content package.json -Raw | ConvertFrom-Json).version
if (-not (Select-String -Path src-tauri\Cargo.toml -Pattern "^version = `"$version`"" -Quiet)) {
    throw "版本不一致：package.json ($version) 与 src-tauri\Cargo.toml 不匹配"
}
if (-not (Test-Path node_modules)) { npm install; if ($LASTEXITCODE) { throw '安装界面依赖失败' } }
python ..\tools\pack.py; if ($LASTEXITCODE) { throw '打包脚本失败' }
npm run build; if ($LASTEXITCODE) { throw '界面编译失败' }
cargo build --release --manifest-path src-tauri\Cargo.toml; if ($LASTEXITCODE) { throw '程序编译失败' }

$release = Join-Path (Split-Path $PSScriptRoot) 'release'
New-Item -ItemType Directory -Force $release | Out-Null
# 发给用户的文件名不带版本号，更新以后名字才不会对不上
$folder = Join-Path $release "消费端 $version"
New-Item -ItemType Directory -Force $folder | Out-Null
$out = Join-Path $folder '麻将科技.exe'
python ..\tools\seal.py src-tauri\target\release\mahjongtech-consumer.exe $out $version; if ($LASTEXITCODE) { throw '签名失败' }

# P1-10: 强制核对 PE FileVersion / ProductVersion / MTSEAL1 尾部版本全部等于 $version，不一致立即中止发布
$vi = (Get-Item $out).VersionInfo
$fileVer = ($vi.FileVersion -replace '\.0$', '')
$prodVer = ($vi.ProductVersion -replace '\.0$', '')
if (-not ($vi.FileVersion.StartsWith($version) -and $vi.ProductVersion.StartsWith($version))) {
    throw "PE 版本属性不一致：期望 $version，实际 FileVersion=$($vi.FileVersion), ProductVersion=$($vi.ProductVersion)"
}
$bytes = [System.IO.File]::ReadAllBytes($out)
$tailVer = [System.Text.Encoding]::ASCII.GetString($bytes, $bytes.Length - 80, 16).Trim([char]0)
if ($tailVer -ne $version) {
    throw "MTSEAL1 签名版本不一致：期望 $version，实际 $tailVer"
}
Write-Host "版本一致性核验通过：package.json = Cargo.toml = PE($($vi.FileVersion)) = MTSEAL1($tailVer)"
"完成：$out"
