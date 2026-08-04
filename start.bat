@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

if not exist "data\logs" mkdir "data\logs"
if not exist ".env" (
  > ".env" echo TYPE=0
  >> ".env" echo OPEN_BROWSER=1
)

set "LOG=%CD%\data\logs\start_log.txt"
echo ==== %DATE% %TIME% start ==== > "%LOG%"
echo CD=%CD%>> "%LOG%"

set "START_TYPE=0"
set "OPEN_BROWSER=1"

for /f "usebackq delims=" %%A in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "$t=0;$o=1; if(Test-Path -LiteralPath '.env'){ Get-Content -LiteralPath '.env' -Encoding UTF8 | ForEach-Object { $line=$_.Trim(); if(-not $line -or $line.StartsWith('#')){ return }; $i=$line.IndexOf('='); if($i -lt 1){ return }; $k=$line.Substring(0,$i).Trim(); $v=$line.Substring($i+1).Trim().Trim([char]34,[char]39); if($k -ieq 'TYPE'){ $n=0; [void][int]::TryParse($v,[ref]$n); $t=$n }; if($k -ieq 'OPEN_BROWSER'){ if($v -match '^(0|false|no|off)$'){ $o=0 } else { $o=1 } } } }; Write-Output $t; Write-Output $o"`) do (
  if not defined _got1 (
    set "START_TYPE=%%A"
    set "_got1=1"
  ) else if not defined _got2 (
    set "OPEN_BROWSER=%%A"
    set "_got2=1"
  )
)
if not "%START_TYPE%"=="1" set "START_TYPE=0"
if not "%OPEN_BROWSER%"=="0" set "OPEN_BROWSER=1"
echo ENV TYPE=%START_TYPE% OPEN_BROWSER=%OPEN_BROWSER%>> "%LOG%"

set "PY="
if exist "%LocalAppData%\Python\pythoncore-3.14-64\python.exe" set "PY=%LocalAppData%\Python\pythoncore-3.14-64\python.exe"
if not defined PY if exist "%LocalAppData%\Python\bin\python.exe" set "PY=%LocalAppData%\Python\bin\python.exe"
if not defined PY if exist "%LocalAppData%\Programs\Python\Python314\python.exe" set "PY=%LocalAppData%\Programs\Python\Python314\python.exe"
if not defined PY if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set "PY=%LocalAppData%\Programs\Python\Python312\python.exe"
if not defined PY if exist "%LocalAppData%\Programs\Python\Python311\python.exe" set "PY=%LocalAppData%\Programs\Python\Python311\python.exe"
if not defined PY if exist "C:\Python314\python.exe" set "PY=C:\Python314\python.exe"
if not defined PY if exist "C:\Python312\python.exe" set "PY=C:\Python312\python.exe"
if not defined PY (
  for /f "delims=" %%I in ('where python 2^>nul') do (
    echo %%I | find /I "WindowsApps" >nul
    if errorlevel 1 if not defined PY set "PY=%%I"
  )
)
if not defined PY (
  color 0C
  echo [ERROR] Python not found
  pause
  exit /b 1
)

if not exist "server\launcher_bridge.py" (
  color 0C
  echo [ERROR] server\launcher_bridge.py not found
  pause
  exit /b 1
)

echo [1/3] Python: %PY%
"%PY%" -V >> "%LOG%" 2>&1
if errorlevel 1 (
  color 0C
  echo [ERROR] Python cannot run
  pause
  exit /b 1
)

echo [2/3] Free ports 8760 / 8765...
if exist "%~dp0server\stop8765.ps1" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\stop8765.ps1" >> "%LOG%" 2>&1
if exist "%~dp0server\stop8760.ps1" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\stop8760.ps1" >> "%LOG%" 2>&1
timeout /t 1 /nobreak >nul

set "EXTRA="
if "%OPEN_BROWSER%"=="0" set "EXTRA=--no-open"

echo [3/3] TYPE=%START_TYPE% OPEN_BROWSER=%OPEN_BROWSER%
echo   http://127.0.0.1:8760/
echo TYPE=%START_TYPE% OPEN_BROWSER=%OPEN_BROWSER%>> "%LOG%"

if "%START_TYPE%"=="1" goto BG

title Toolbox foreground
color 0B
echo TYPE=0 close window to stop
"%PY%" -u server\launcher_bridge.py --host 127.0.0.1 --port 8760 --auto-start %EXTRA%
set "EC=%ERRORLEVEL%"
echo exit=%EC%>> "%LOG%"
if not "%EC%"=="0" (
  color 0C
  echo [ERROR] exit %EC%
  type "%LOG%"
  pause
)
exit /b %EC%

:BG
title Toolbox background
color 0B
echo TYPE=1 background. stop with stop.bat
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\start_bg.ps1" -Python "%PY%" -WorkDir "%CD%" -OpenBrowser "%OPEN_BROWSER%"
set "EC=%ERRORLEVEL%"
echo bg_exit=%EC%>> "%LOG%"
if not "%EC%"=="0" (
  color 0C
  echo [ERROR] background failed. see data\logs\bridge_out.log / bridge_err.log
  if exist "data\logs\bridge_err.log" type "data\logs\bridge_err.log"
  if exist "data\logs\bridge_out.log" type "data\logs\bridge_out.log"
  pause
  exit /b %EC%
)
echo OK http://127.0.0.1:8760/
timeout /t 3 /nobreak >nul
exit /b 0
