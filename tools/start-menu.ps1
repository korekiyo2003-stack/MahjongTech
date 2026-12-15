# 把消费端、管理后端、开发端放进开始菜单（并补齐桌面「消费端」图标），这样按 Windows 键输入中文或英文都能直接搜到并打开。
# 文件夹搬家或出新版后重新运行一次即可。
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$desk = Join-Path (Split-Path $root) 'riichi-app'
$newest = Get-ChildItem (Join-Path $root 'release') -Directory -Filter '消费端 *' |
    Where-Object { Test-Path (Join-Path $_.FullName '麻将科技.exe') } |
    Sort-Object { [version]($_.Name -replace '^消费端 ') } | Select-Object -Last 1

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;

public static class NativeShortcut {
    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    private class ShellLink {}

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    private interface IShellLinkW {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszFile, int cch, IntPtr pfd, uint fFlags);
        void GetIDList(out IntPtr ppidl);
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszName, int cch);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszDir, int cch);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszArgs, int cch);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
        void GetHotkey(out short pwHotkey);
        void SetHotkey(short wHotkey);
        void GetShowCmd(out int piShowCmd);
        void SetShowCmd(int iShowCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszIconPath, int cch, out int piIcon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, uint dwReserved);
        void Resolve(IntPtr hwnd, uint fFlags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern void SHChangeNotify(int wEventId, uint uFlags, string dwItem1, string dwItem2);

    public static void Create(string lnkPath, string targetPath, string workDir, string description) {
        var link = (IShellLinkW)new ShellLink();
        link.SetPath(targetPath);
        link.SetWorkingDirectory(workDir);
        link.SetIconLocation(targetPath, 0);
        if (!string.IsNullOrEmpty(description)) link.SetDescription(description);
        ((IPersistFile)link).Save(lnkPath, true);
        Marshal.FinalReleaseComObject(link);
    }

    public static void NotifyDir(string dirPath) {
        const int SHCNE_UPDATEDIR = 0x00001000;
        const uint SHCNF_PATHW = 0x0005;
        SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW, dirPath, null);
    }
}
"@

$menu = [Environment]::GetFolderPath('Programs')
$desktop = [Environment]::GetFolderPath('Desktop')

# 清理旧命名避免开始菜单出现重复项
$oldLnk = Join-Path $menu '麻将科技 MahjongTech.lnk'
if (Test-Path -LiteralPath $oldLnk) { Remove-Item -LiteralPath $oldLnk -Force -ErrorAction SilentlyContinue }

$apps = @(
    @('管理后端 MahjongAdmin', (Join-Path $root 'admin\MahjongAdmin.exe'), '麻将科技 · 管理后端'),
    @('开发端 RiichiDesk', (Join-Path $desk 'bin\RiichiDesk.exe'), '麻将科技 · 开发端')
)
if ($newest) {
    $consumerExe = Join-Path $newest.FullName '麻将科技.exe'
    $apps += , @('麻将科技 消费端 MahjongTech', $consumerExe, '麻将科技 · 消费端 Q群592911491')
}

foreach ($a in $apps) {
    $name, $exe, $desc = $a
    if (-not (Test-Path -LiteralPath $exe)) { "没有这个程序，跳过：$exe"; continue }
    $lnk = Join-Path $menu "$name.lnk"
    [NativeShortcut]::Create($lnk, $exe, (Split-Path $exe), $desc)
    "$name -> $exe"
}

# 同时在桌面补齐「消费端.lnk」，与「开发端.lnk」「管理后端.lnk」保持一致
if ($newest) {
    $consumerExe = Join-Path $newest.FullName '麻将科技.exe'
    [NativeShortcut]::Create((Join-Path $desktop '消费端.lnk'), $consumerExe, (Split-Path $consumerExe), '麻将科技 · 消费端 Q群592911491')
    # 登记 App Paths，Win+R 也能直接启动
    foreach ($alias in @('MahjongTech.exe', '麻将科技.exe')) {
        $reg = "HKCU:\Software\Microsoft\Windows\CurrentVersion\App Paths\$alias"
        New-Item -Path $reg -Force | Out-Null
        Set-ItemProperty -Path $reg -Name '(Default)' -Value $consumerExe
        Set-ItemProperty -Path $reg -Name 'Path' -Value (Split-Path $consumerExe)
    }
}

[NativeShortcut]::NotifyDir($menu)
[NativeShortcut]::NotifyDir($desktop)
