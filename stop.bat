@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Stop Toolbox
color 0E
echo Stopping 8760 and 8765...
if exist "%~dp0server\stop8765.ps1" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\stop8765.ps1"
if exist "%~dp0server\stop8760.ps1" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\stop8760.ps1"
if exist "%~dp0data\logs\bridge.pid" del /f /q "%~dp0data\logs\bridge.pid" >nul 2>&1
timeout /t 1 /nobreak >nul
echo Done.
pause
