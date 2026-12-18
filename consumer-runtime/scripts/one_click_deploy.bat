@echo off
chcp 65001 >nul
title 麻将科技 · 消费端启动引导
setlocal enabledelayedexpansion

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8780"
set "SCRIPT_DIR=%~dp0"

REM 普通用户首选：直接启动同目录、上级目录或克隆仓库 release 里的 麻将科技.exe（内置环境管理中心，无需命令行）
if exist "%SCRIPT_DIR%..\..\麻将科技.exe" (
    start "" "%SCRIPT_DIR%..\..\麻将科技.exe"
    exit /b 0
)
if exist "%SCRIPT_DIR%..\麻将科技.exe" (
    start "" "%SCRIPT_DIR%..\麻将科技.exe"
    exit /b 0
)
for /f "delims=" %%E in ('dir /b /s "%SCRIPT_DIR%..\..\release\消费端*\麻将科技.exe" 2^>nul') do (
    start "" "%%E"
    exit /b 0
)

REM 便携/命令行模式：优先使用麻将科技自有 Python 沙盒，不再依赖任何开发机 D 盘路径
set "PY="
if exist "%LOCALAPPDATA%\MahjongTech\Consumer\runtime\python.exe" set "PY=%LOCALAPPDATA%\MahjongTech\Consumer\runtime\python.exe"
if not defined PY if exist "%SCRIPT_DIR%..\.venv\Scripts\python.exe" set "PY=%SCRIPT_DIR%..\.venv\Scripts\python.exe"
if not defined PY (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        if not defined PY set "PY=%%P"
    )
)

if not defined PY (
    echo [麻将科技] 未找到可用的 Python 运行环境。
    echo 请直接双击运行「麻将科技.exe」，在软件内「环境管理中心」一键自动部署所需环境（无需手动安装 Python）。
    pause
    exit /b 2
)

"%PY%" "%SCRIPT_DIR%deploy_consumer_env.py" up --port %PORT%
set "EC=%ERRORLEVEL%"
if not "%EC%"=="0" (
    echo [麻将科技] 启动未完成（退出码 %EC%），建议直接运行「麻将科技.exe」并在「环境管理中心」查看详细诊断。
    pause
)
endlocal & exit /b %EC%
