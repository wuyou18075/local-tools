@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
title Restart Toolbox
color 0B
echo ========================================
echo   Restart Toolbox (clean + stop + start)
echo ========================================
echo.

echo [1/3] Cleaning cache and logs...
if exist "%~dp0server\__pycache__" rmdir /s /q "%~dp0server\__pycache__" >nul 2>&1
del /f /q "%~dp0data\logs\*.log" >nul 2>&1
del /f /q "%~dp0data\logs\backups\*.json" >nul 2>&1
echo   cleaned.
echo.

echo [2/3] Stopping 8760 / 8765...
if exist "%~dp0server\stop8765.ps1" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\stop8765.ps1" >nul 2>&1
if exist "%~dp0server\stop8760.ps1" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\stop8760.ps1" >nul 2>&1
if exist "%~dp0data\logs\bridge.pid" del /f /q "%~dp0data\logs\bridge.pid" >nul 2>&1
timeout /t 1 /nobreak >nul
echo   stopped.
echo.

echo [3/3] Starting...
echo.
call "%~dp0start.bat"
