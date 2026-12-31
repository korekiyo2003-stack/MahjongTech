# 默认构建仅供发行方使用。检查环境和本地测试都不需要密钥。
[CmdletBinding(DefaultParameterSetName='Publish')]
param(
    [Parameter(ParameterSetName='Check')][switch]$CheckOnly,
    [Parameter(ParameterSetName='Verify')][switch]$Verify
)
$ErrorActionPreference = 'Stop'
$oldPath = $env:Path
$oldEncodedFlags = $env:CARGO_ENCODED_RUSTFLAGS
$oldFlags = $env:RUSTFLAGS
$oldPack = $env:MT_PACK_PATH
$oldRustupAutoInstall = $env:RUSTUP_AUTO_INSTALL
$testPack = $null

. "$PSScriptRoot\..\consumer-runtime\scripts\python-tools.ps1"

function Assert-BuildVersion {
    $v = & $python -I -B -X utf8 ..\tools\pack.py --check-version
    if ($LASTEXITCODE -or !$v) { throw '请统一 package.json、package-lock.json、Cargo.toml 和 Cargo.lock 的版本号。' }
    return $v
}

Push-Location -LiteralPath $PSScriptRoot
try {
    if (![Environment]::Is64BitOperatingSystem -or $env:OS -ne 'Windows_NT') {
        throw '桌面端需要 Windows x64 构建环境。'
    }
    if ($env:NODE_HOME) { $env:Path = "$env:NODE_HOME;$env:Path" }
    if ($env:CARGO_HOME) { $env:Path = "$env:CARGO_HOME\bin;$env:Path" }
    elseif (Test-Path "$HOME\.cargo\bin\cargo.exe") { $env:Path = "$HOME\.cargo\bin;$env:Path" }
    $missing = @()
    $python = $null
    $compatible = $null
    foreach ($candidate in (Get-PythonCandidates | Select-Object -Unique)) {
        if (!(Test-ConsumerPython $candidate)) { continue }
        $compatible = $candidate
        $testCrypto = 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM;print(1)'
        if ((Get-ProbeOutput $candidate @('-I','-B','-c',$testCrypto)) -eq '1') {
            $python = (Resolve-Path -LiteralPath $candidate).Path
            break
        }
    }
    if (!$python) {
        if ($compatible) {
            $missing += "检测到 CPython 3.12 x64，但无法加载 cryptography。请在开发虚拟环境中运行 python -m pip install cryptography，或用 MAHJONGTECH_PYTHON 指向已装依赖的 python.exe。"
        } else {
            $missing += '需要 CPython 3.12 x64。请安装该版本及 cryptography，或将 MAHJONGTECH_PYTHON 指向已有的 python.exe 绝对路径。'
        }
    }

    $node = $null
    $npm = $null
    foreach ($app in (Get-Command node.exe -All -CommandType Application -ErrorAction SilentlyContinue)) {
        $candidate = $app.Source
        $candidateVersion = Get-ProbeOutput $candidate @('-p','process.versions.node')
        if ($candidateVersion -notmatch '^\d+\.\d+\.\d+$' -or !$candidateVersion) { continue }
        $v = [version]$candidateVersion
        if (!(($v.Major -eq 20 -and $v -ge [version]'20.19') -or $v -ge [version]'22.12')) { continue }
        if ((Get-ProbeOutput $candidate @('-p','process.arch')) -ne 'x64') { continue }
        $node = $candidate
        $nodeVersion = $candidateVersion
        $env:Path = "$(Split-Path -Parent $node);$env:Path"
        foreach ($cmd in (Get-Command npm.cmd -All -CommandType Application -ErrorAction SilentlyContinue)) {
            if ((Get-ProbeOutput $cmd.Source @('--offline','--no-update-notifier','--version')) -match '^\d+\.\d+\.\d+') {
                $npm = $cmd.Source
                break
            }
        }
        if ($npm) { break }
    }
    if (!$node) {
        $missing += '需要 x64 版 Node.js 20.19+（20.x）或 22.12+ 及 npm，建议 Node 24。'
    } elseif (!$npm) {
        $missing += '找不到可用的 npm.cmd。请检查 Node.js 自带的 npm 和 PATH。'
    }
    # Checking only .bin stubs would accept missing JS packages or native Windows binaries.
    $frontendOk = (Test-Path node_modules\.bin\vite.cmd -PathType Leaf) -and (Test-Path node_modules\.bin\tsc.cmd -PathType Leaf)
    if ($node -and $frontendOk) {
        $testDeps = "const l=require('./package-lock.json').packages,p=require('./package.json');" +
            "const keys=Object.keys({...p.dependencies,...p.devDependencies}).map(n=>'node_modules/'+n)" +
            ".concat(Object.keys(l).filter(n=>n.includes('win32-x64')));" +
            "keys.every(n=>require('./'+n+'/package.json').version===l[n].version)"
        $frontendOk = (Get-ProbeOutput $node @('-p',$testDeps)) -eq 'true'
    }
    if (!$frontendOk) {
        $missing += '桌面前端依赖缺失或版本不符。在项目根目录执行 npm.cmd --prefix desktop ci。'
    }

    # A preflight must not let rustup silently install a missing toolchain.
    $env:RUSTUP_AUTO_INSTALL = '0'
    $cargo = Find-ToolPath 'cargo.exe'
    $rust = Get-ProbeOutput (Find-ToolPath 'rustc.exe') @('-vV')
    if (!($rust -match '^host: x86_64-pc-windows-msvc$') -or !(Get-ProbeOutput $cargo @('--version'))) {
        $missing += '需要 Rust stable x86_64-pc-windows-msvc 和 Cargo。安装后请重新打开终端。'
    }
    $vswhere = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio\Installer\vswhere.exe'
    $vs = Get-ProbeOutput $vswhere @('-latest','-products','*','-requires','Microsoft.VisualStudio.Component.VC.Tools.x86.x64','-property','installationPath')
    if (!($vs -and (Test-Path "$vs\VC\Tools\MSVC\*\bin\Hostx64\x64\cl.exe")) -and !(Find-ToolPath 'cl.exe')) {
        $missing += '需要 Visual Studio 的「使用 C++ 的桌面开发」和 MSVC x64 工具。'
    }
    $sdk = (Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows Kits\Installed Roots' -ErrorAction SilentlyContinue).KitsRoot10
    $sdkReady = $false
    foreach ($dir in @($env:WindowsSdkDir, $sdk)) {
        if ($dir -and (Test-Path "$dir\Lib\*\um\x64\kernel32.lib") -and (Test-Path "$dir\Include\*\um\windows.h") -and (Test-Path "$dir\bin\*\x64\rc.exe")) {
            $sdkReady = $true
            break
        }
    }
    if (!$sdkReady) { $missing += '需要 Windows 10 或 11 SDK。请在 Visual Studio Installer 的单个组件中选择 Windows SDK。' }
    if ($missing.Count) { throw ("缺少以下构建条件" + [Environment]::NewLine + ($missing -join [Environment]::NewLine)) }
    $version = Assert-BuildVersion
    $env:Path = "$(Split-Path -Parent $python);$env:Path"
    Write-Host "构建环境检测通过，源码 $version，Python $python，Node $nodeVersion，$($rust[0])"
    if ($CheckOnly) { return }

    if ($Verify) {
        $testPack = Join-Path ([IO.Path]::GetTempPath()) ("mt-verify-" + [guid]::NewGuid().ToString('N') + '.bin')
        $env:MT_PACK_PATH = $testPack
    } else {
        $env:MT_PACK_PATH = $null
        $folder = Join-Path (Split-Path -Parent $PSScriptRoot) "release\消费端 $version"
        $out = Join-Path $folder '麻将科技.exe'
        if (Test-Path -LiteralPath $out) { throw "该版本已经存在，请先更新版本号。$out" }
        & $python -I -B -X utf8 ..\tools\pack.py --check-key
        if ($LASTEXITCODE) { throw '缺少发行封包密钥。仅本地验证可用 -Verify。' }
        & $python -I -B -X utf8 ..\tools\seal.py --check
        if ($LASTEXITCODE) { throw '请检查发行签名密钥。仅本地验证可用 -Verify。' }
    }

    & $npm run build:hud
    if ($LASTEXITCODE) { throw 'HUD 编译失败。' }
    & $npm run build
    if ($LASTEXITCODE) { throw '桌面界面编译失败。' }
    if ($Verify) {
        & $python -I -B -X utf8 ..\tools\pack.py --test-pack
        if ($LASTEXITCODE) { throw '运行脚本与 HUD 校验失败。' }
        & $cargo test --locked --manifest-path src-tauri\Cargo.toml --bin mahjongtech-consumer -- --test-threads=1
        if ($LASTEXITCODE) { throw '桌面测试未通过。' }
        return
    }
    & $python -I -B -X utf8 ..\tools\pack.py
    if ($LASTEXITCODE) { throw '封包失败。' }
    # Preserve flags as separate arguments even when project and Cargo paths contain spaces.
    $encoded = $env:CARGO_ENCODED_RUSTFLAGS
    $flags = if ($encoded) { @($encoded.Split([char]31)) } else { @($oldFlags -split '\s+' | Where-Object { $_ }) }
    $cargoRoot = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $HOME '.cargo' }
    $rootPath = Split-Path -Parent $PSScriptRoot
    $env:CARGO_ENCODED_RUSTFLAGS = (@($flags) + @('-C','target-feature=+crt-static',
        "--remap-path-prefix=$HOME=/home/builder","--remap-path-prefix=$cargoRoot=/cargo",
        "--remap-path-prefix=$rootPath=/source")) -join [char]31
    & $cargo build --locked --release --manifest-path src-tauri\Cargo.toml
    if ($LASTEXITCODE) { throw '桌面程序编译失败。' }
    $targetDir = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { 'src-tauri\target' }
    $exe = Join-Path $targetDir 'release\mahjongtech-consumer.exe'
    $vi = (Get-Item -LiteralPath $exe).VersionInfo
    $expected = @($version, "$version.0")
    if ($vi.FileVersion -notin $expected -or $vi.ProductVersion -notin $expected) {
        throw "PE 属性与目标版本 $version 不符。"
    }
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    $stage = Join-Path $folder ('.stage-' + [guid]::NewGuid().ToString('N') + '.exe')
    try {
        & $python -I -B -X utf8 ..\tools\seal.py $exe $stage $version
        if ($LASTEXITCODE) { throw '签名失败。' }
        $bytes = [IO.File]::ReadAllBytes($stage)
        $tail = [Text.Encoding]::ASCII.GetString($bytes, $bytes.Length - 88, 24)
        if ($tail.TrimEnd([char]0) -cne ('MTSEAL1' + [char]0 + $version)) { throw 'MTSEAL1 签名版本不符。' }
        [IO.File]::Move($stage, $out)
        Write-Host "已完成 $out"
    } finally {
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage }
    }
} finally {
    if ($testPack -and (Test-Path -LiteralPath $testPack)) { Remove-Item -LiteralPath $testPack }
    $env:Path = $oldPath
    $env:CARGO_ENCODED_RUSTFLAGS = $oldEncodedFlags
    $env:RUSTFLAGS = $oldFlags
    $env:MT_PACK_PATH = $oldPack
    $env:RUSTUP_AUTO_INSTALL = $oldRustupAutoInstall
    Pop-Location
}
