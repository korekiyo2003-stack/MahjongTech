# Test a fully downloaded, signed update with an unmodified historical EXE.
# No deployment, credentials, production writes or shell/UI scripting.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Candidate,
    [Parameter(Mandatory)][string[]]$Previous,
    [Parameter(Mandatory)][string]$TestRoot,
    [switch]$Relocated,
    [string]$Python = $env:MAHJONGTECH_PYTHON
)
$ErrorActionPreference = 'Stop'
if (!$Python) { throw 'Set MAHJONGTECH_PYTHON first' }
function Read-VerifiedPackage([string]$Path) {
    $result = & $Python -I -B -X utf8 "$PSScriptRoot\verify_seal.py" $Path
    if ($LASTEXITCODE) { throw "Invalid signature: $Path" }
    $info = $result | ConvertFrom-Json
    $pe = (Get-Item -LiteralPath $Path).VersionInfo.ProductVersion
    if ($pe -notin @($info.version, ($info.version + '.0'))) { throw "PE/MTSEAL1 mismatch: $Path" }
    return $info
}
$latest = Read-VerifiedPackage $Candidate
$root = [IO.Path]::GetFullPath($TestRoot)
if (Test-Path -LiteralPath $root) { throw 'TestRoot must be new' }
[void][IO.Directory]::CreateDirectory($root)
$failures = @()
foreach ($source in $Previous) {
    $id = [guid]::NewGuid().ToString('N').Substring(0,12)
    $suite = Join-Path $root "升级 $id"
    $baseDir = Join-Path $suite 'home'
    $homeDir = if ($Relocated) { Join-Path $suite '移动过的资料' } else { $baseDir }
    $update = Join-Path $homeDir 'update'
    $name = "upgrade-$id"
    $exe = Join-Path $suite "$name.exe"
    $original = $null
    try {
        $mutex = $null
        if (Get-Process -Name '麻将科技' -ErrorAction SilentlyContinue) { throw 'Existing client detected' }
        try { $openedMutex = [Threading.Mutex]::TryOpenExisting('Local\MahjongTech.Consumer',[ref]$mutex) }
        catch [UnauthorizedAccessException] {
            # The sandbox does not expose other desktops. Keep the original EXE's own single-instance check.
            Write-Verbose 'Mutex query unavailable on this desktop'
            $openedMutex = $false
        }
        if ($openedMutex) {
            $mutex.Dispose()
            throw 'Existing client detected in this test session'
        }
        [void][IO.Directory]::CreateDirectory($update)
        [void][IO.Directory]::CreateDirectory("$homeDir\roaming\Microsoft\Windows\Start Menu\Programs")
        if ($Relocated) {
            [void][IO.Directory]::CreateDirectory($baseDir)
            [IO.File]::WriteAllText("$baseDir\location.json", (@{home=$homeDir;old=''}|ConvertTo-Json -Compress))
        }
        Copy-Item -LiteralPath $source -Destination $exe
        $from = Read-VerifiedPackage $exe
        if ([version]$from.version -ge [version]$latest.version) { throw 'Not an upgrade' }
        Copy-Item -LiteralPath $Candidate -Destination "$update\new.exe"
        if ((Get-FileHash -LiteralPath "$update\new.exe").Hash -ne $latest.sha256) { throw 'Stage mismatch' }
        [IO.File]::WriteAllText("$update\ready.txt", $latest.version)
        [IO.File]::WriteAllText("$homeDir\settings.json", '{"web":true,"port":7878,"hide_male":false,"hide_female":false,"game":"","exit":"quit","auto_update":true,"launch_game":false,"auto_up":false,"start_menu":false,"collect_replays":false}')
        if ($Relocated) {
            [IO.File]::WriteAllText("$baseDir\settings.json", '{"web":true,"auto_update":false,"launch_game":false,"auto_up":false,"start_menu":false,"exit":"quit"}')
        }
        $markers = @('models\keep-test.dat','replays\keep-test.dat','study\keep-test.dat')
        foreach ($f in $markers) {
            [void][IO.Directory]::CreateDirectory((Split-Path "$homeDir\$f"))
            [IO.File]::WriteAllText("$homeDir\$f", $id)
        }
        $start = [Diagnostics.ProcessStartInfo]::new()
        $start.FileName = $exe
        $start.WorkingDirectory = $suite
        $start.UseShellExecute = $false
        $start.WindowStyle = 'Hidden'
        $start.EnvironmentVariables['MAHJONGTECH_HOME'] = $baseDir
        $start.EnvironmentVariables['APPDATA'] = "$homeDir\roaming"
        $start.EnvironmentVariables['LOCALAPPDATA'] = "$homeDir\local"
        $start.EnvironmentVariables['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = '--host-resolver-rules="MAP * ~NOTFOUND, EXCLUDE tauri.localhost, EXCLUDE localhost"'
        foreach ($k in @($start.EnvironmentVariables.Keys)) {
            if ($k -match '^(MT_|RIICHI_|MAHJONGTECH_PYTHON|MODELS_DIR|STUDY_DATA|REPLAYS_DIR|RELAY_DATA)') {
                $start.EnvironmentVariables.Remove($k)
            }
        }
        $original = [Diagnostics.Process]::Start($start)
        if (!$original.WaitForExit(25000)) { throw 'Previous EXE did not enter update path' }
        $deadline = [DateTime]::UtcNow.AddSeconds(75)
        $opened = Join-Path $update 'opened.txt'
        while ([DateTime]::UtcNow -lt $deadline -and !(Test-Path -LiteralPath $opened)) {
            Start-Sleep -Milliseconds 200
        }
        if (!(Test-Path -LiteralPath $opened) -or [IO.File]::ReadAllText($opened) -ne $latest.version) {
            throw 'Missing startup acknowledgement'
        }
        $live = @(Get-Process -Name $name -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe -and $_.Id -ne $original.Id })
        if ($live.Count -ne 1 -or $live[0].ProductVersion -ne $latest.version) { throw 'Wrong running EXE' }
        if ((Get-FileHash -LiteralPath $exe).Hash -ne $latest.sha256) { throw 'Installed bytes mismatch' }
        foreach ($f in $markers) {
            if ([IO.File]::ReadAllText("$homeDir\$f") -ne $id) { throw "Marker missing $f" }
        }
        $settings = Get-Content "$homeDir\settings.json" -Raw -Encoding utf8 | ConvertFrom-Json
        if (!$settings.web -or $settings.start_menu -or $settings.launch_game) { throw 'Settings changed' }
        $row = [pscustomobject]@{from=$from.version; sha=$from.sha256; oldPid=$original.Id; to=$latest.version; installed=$latest.sha256; pid=$live[0].Id; path=$exe; data=$markers.Count; opened=$true; relocated=$Relocated.IsPresent}
        $row | ConvertTo-Json | Set-Content "$suite\result.json" -Encoding utf8
        $row | ConvertTo-Json -Compress
    } catch {
        $failures += "$source -> $($_.Exception.Message)"
        Write-Warning $failures[-1]
    } finally {
        # Stop only the unique disposable copy, never another installed client.
        foreach ($app in @(Get-Process -Name $name -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe })) {
            if (!$app.HasExited) {
                [void]$app.CloseMainWindow()
                if (!$app.WaitForExit(3500)) { $app.Kill(); [void]$app.WaitForExit(3000) }
            }
        }
        Start-Sleep -Milliseconds 900
    }
}
if ($failures.Count) { throw ($failures -join [Environment]::NewLine) }
