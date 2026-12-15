# 编译消费端，成品放到 ..\release\消费端 <版本>\麻将科技.exe，单个文件，直接发给用户就能用。
# 版本号改两处：package.json 和 src-tauri\Cargo.toml。
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:Path = "D:\AImajon\.cache\cargo-win\bin;D:\Programs\node-temp\node-v26.13.0-win-x64;$env:Path"
$env:RUSTUP_HOME = 'D:\AImajon\.cache\rustup-win'
$env:CARGO_HOME = 'D:\AImajon\.cache\cargo-win'
# 把 C 运行库编进 exe，用户电脑不用另装 VC++ 运行库
$env:RUSTFLAGS = '-C target-feature=+crt-static'

$version = (Get-Content package.json -Raw | ConvertFrom-Json).version
if (-not (Select-String -Path src-tauri\Cargo.toml -Pattern "^version = `"$version`"" -Quiet)) { throw "package.json 和 src-tauri\Cargo.toml 的版本号不一致" }
if (-not (Test-Path node_modules)) { npm install; if ($LASTEXITCODE) { throw '安装界面依赖失败' } }
python ..\tools\pack.py; if ($LASTEXITCODE) { throw '打包脚本失败' }
npm run build; if ($LASTEXITCODE) { throw '界面编译失败' }
cargo build --release --locked --manifest-path src-tauri\Cargo.toml; if ($LASTEXITCODE) { throw '程序编译失败' }

$release = Join-Path (Split-Path $PSScriptRoot) 'release'
New-Item -ItemType Directory -Force $release | Out-Null
# 发给用户的文件名不带版本号，更新以后名字才不会对不上
$folder = Join-Path $release "消费端 $version"
New-Item -ItemType Directory -Force $folder | Out-Null
$out = Join-Path $folder '麻将科技.exe'
python ..\tools\seal.py src-tauri\target\release\mahjongtech-consumer.exe $out $version; if ($LASTEXITCODE) { throw '签名失败' }
"完成：$out"
