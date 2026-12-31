function Find-ToolPath([string]$Name) {
    $app = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($app) { return $app.Source }
}

function Get-ProbeOutput([string]$File, [string[]]$Options) {
    $ErrorActionPreference = 'Continue'
    if (!$File -or !(Test-Path -LiteralPath $File -PathType Leaf)) { return }
    try { $output = & $File @Options 2>$null } catch { return }
    if ($LASTEXITCODE -eq 0) { return $output }
}

function Test-ConsumerPython([string]$Exe) {
    # Skip Windows Store aliases, remote paths, and accidental directory/script names.
    if (!$Exe -or $Exe -notmatch '^[A-Za-z]:[\\/].+\.exe$' -or $Exe -match '[\\/]WindowsApps[\\/]') { return $false }
    $probe = "import sys,sysconfig;print(int(sys.implementation.name=='cpython' and sys.version_info[:2]==(3,12) and sysconfig.get_platform()=='win-amd64'))"
    return ((Get-ProbeOutput $Exe @('-I','-B','-c',$probe)) -eq '1')
}

function Get-PythonCandidates {
    $project = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    if ($env:MAHJONGTECH_PYTHON) { $env:MAHJONGTECH_PYTHON }
    foreach ($dir in @($env:VIRTUAL_ENV, "$project\.venv", "$project\consumer-runtime\.venv", "$project\desktop\.venv")) {
        if ($dir) { [IO.Path]::Combine($dir, 'Scripts\python.exe') }
    }
    if ($env:CONDA_PREFIX) { [IO.Path]::Combine($env:CONDA_PREFIX, 'python.exe') }
    Get-Command python.exe -All -CommandType Application -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notmatch '\\WindowsApps\\' } | ForEach-Object { $_.Source }
    foreach ($line in (Get-ProbeOutput (Find-ToolPath 'py.exe') @('-0p'))) {
        if ($line -match '([A-Za-z]:\\.*python\.exe)\s*$') { $Matches[1] }
    }
    foreach ($scope in @('HKCU','HKLM')) {
        $k = "$scope" + ':\Software\Python\PythonCore\3.12\InstallPath'
        $key = Get-Item -LiteralPath $k -ErrorAction SilentlyContinue
        if ($key) {
            if ($key.GetValue('ExecutablePath')) { $key.GetValue('ExecutablePath') }
            if ($key.GetValue('')) { [IO.Path]::Combine($key.GetValue(''), 'python.exe') }
        }
    }
    Get-ProbeOutput (Find-ToolPath 'uv.exe') @('python','find','3.12','--offline','--no-python-downloads')
}


function Find-ConsumerDesktop([string]$Project) {
    $manifest = Join-Path $Project 'desktop\package.json'
    if (!(Test-Path -LiteralPath $manifest -PathType Leaf)) { return }
    try {
        $version = (Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json).version
    } catch { return }
    if ($version -notmatch '^\d+\.\d+\.\d+$') { return }
    foreach ($name in @('麻将科技.exe','consumer-runtime\麻将科技.exe','consumer-runtime\scripts\麻将科技.exe',"release\消费端 $version\麻将科技.exe")) {
        $path = Join-Path $Project $name
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            $meta = (Get-Item -LiteralPath $path).VersionInfo
            $expected = @($version, "$version.0")
            if ($meta.FileVersion -in $expected -and $meta.ProductVersion -in $expected) { return $path }
        }
    }
}
