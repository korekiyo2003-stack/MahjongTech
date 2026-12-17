# Detached RIICHI Consumer Stack Launcher (survives terminal close)
# Developer single-click-owner architecture: :7878 runs --no-exec-bridge (KinHook + ConsumerTelemetryHook)
# and :8780 owns all AI inference & Win32 execution so two bots never fight over the mouse cursor.
param(
    [int]$Port = 8780,
    [switch]$NoHud,
    [switch]$WithGame,
    [switch]$WithConsumerApp,
    [switch]$SkinsOnly,
    [switch]$WithExecBridge
)
$AppRoot = (Resolve-Path "$PSScriptRoot\..").Path
$Py = "D:\AImajon\RIICHI-LAB\.venv\Scripts\python.exe"
$Deploy = Join-Path $PSScriptRoot "deploy_consumer_env.py"
$argsList = @($Deploy, "up", "--port", "$Port")
if (-not $NoHud) { $argsList += "--with-hud" }
if ($WithGame) { $argsList += "--with-game" }
if ($WithConsumerApp) { $argsList += "--with-consumer-app" }
if ($SkinsOnly) { $argsList += "--skins-only" }
if ($WithExecBridge) { $argsList += "--with-exec-bridge" }

& $Py @argsList
exit $LASTEXITCODE
