@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Clean Cache and Logs
color 0B
echo ========================================
echo   Clean Cache and Logs
echo ========================================
echo.

echo [1/3] Cleaning logs...
if exist "%~dp0data\logs\*.log" del /f /q "%~dp0data\logs\*.log" >nul 2>&1
if exist "%~dp0data\logs\backups\*.json" del /f /q "%~dp0data\logs\backups\*.json" >nul 2>&1
echo   done.

echo [2/3] Cleaning python cache...
if exist "%~dp0server\__pycache__" rmdir /s /q "%~dp0server\__pycache__" >nul 2>&1
echo   done.

echo [3/3] Cleaning tmp files...
del /f /q "%~dp0data\*.tmp" >nul 2>&1
echo   done.

echo.
echo ========================================
echo   Clean finished.
echo   Kept: data\logs\, web pages, configs
echo ========================================
pause
