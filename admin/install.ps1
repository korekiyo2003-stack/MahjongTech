# 在桌面建快捷方式「管理后端」，并去掉旧名字的。文件夹搬家后重新运行一次。
$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'MahjongAdmin.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw '还没有编译，请先运行 build.ps1' }
$desktop = [Environment]::GetFolderPath('Desktop')
$link = Join-Path $desktop '管理后端.lnk'
$temp = Join-Path $desktop 'MahjongTechAdmin-tmp.lnk'   # WScript.Shell 存不了中文名，先用英文名再改名
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($temp)
$s.TargetPath = $exe
$s.WorkingDirectory = $PSScriptRoot
$s.IconLocation = (Join-Path $PSScriptRoot 'icons\icon.ico') + ',0'
$s.Save()
Move-Item -LiteralPath $temp -Destination $link -Force
$old = Join-Path $desktop '麻将科技 用户管理.lnk'
if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old }
& (Join-Path (Split-Path $PSScriptRoot) 'tools\start-menu.ps1')   # 放进开始菜单，按 Windows 键能搜到
$link
