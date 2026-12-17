@echo off
chcp 65001 >nul
title RIICHI Consumer One-Click Deploy
setlocal
set "PORT=%~1"
if "%PORT%"=="" set "PORT=8780"
D:\AImajon\RIICHI-LAB\.venv\Scripts\python.exe "%~dp0deploy_consumer_env.py" up --port %PORT% --with-game --with-hud --with-consumer-app
set "EC=%ERRORLEVEL%"
endlocal & exit /b %EC%
