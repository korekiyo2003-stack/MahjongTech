@echo off
chcp 65001 >nul
title 麻将科技 · 消费端启动引导
setlocal DisableDelayedExpansion

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8780"
set "SCRIPT_DIR=%~dp0"

REM 便携目录可能只有启动器和桌面程序，保留直接启动能力。
if not exist "%SCRIPT_DIR%..\..\desktop\package.json" (
    for %%F in ("%SCRIPT_DIR%麻将科技.exe" "%SCRIPT_DIR%..\麻将科技.exe" "%SCRIPT_DIR%..\..\麻将科技.exe") do (
        if exist "%%~fF" (
            start "" "%%~fF"
            exit /b 0
        )
    )
)
REM 从源码目录双击时只选择版本匹配的桌面程序，否则进入后端启动检查。
powershell.exe -NoProfile -File "%SCRIPT_DIR%start_consumer.ps1" -Port "%PORT%" -PreferDesktop
set "EC=%ERRORLEVEL%"
if not "%EC%"=="0" pause
endlocal & exit /b %EC%
