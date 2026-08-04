@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Restart Toolbox
color 0B
echo ========================================
echo   Restart Toolbox (stop then start)
echo ========================================
echo.

echo [1/2] Stopping 8760 / 8765...
if exist "%~dp0server\stop8765.ps1" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\stop8765.ps1" >nul 2>&1
if exist "%~dp0server\stop8760.ps1" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\stop8760.ps1" >nul 2>&1
if exist "%~dp0data\logs\bridge.pid" del /f /q "%~dp0data\logs\bridge.pid" >nul 2>&1
timeout /t 1 /nobreak >nul
echo   stopped.

echo [2/2] Starting...
echo.
call "%~dp0start.bat"
