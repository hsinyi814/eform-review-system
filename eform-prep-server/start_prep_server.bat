@echo off
REM Start the local preprocessing service (keep this window open).
REM Keep this file ASCII only: Chinese text in a .bat can be mis-parsed by cmd.exe.
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
setlocal EnableExtensions
cd /d "%~dp0"

REM ===== 1) Find .venv and run it once to see whether it works =====
set "PY="
set "VENV="
for %%d in (".venv" "..\.venv" "..\..\.venv") do (
  if not defined PY if exist "%%~d\Scripts\python.exe" call :tryvenv "%%~fd"
)
if defined PY goto run

REM ===== 2) No .venv or it is broken: find any working Python on this PC (no hard-coded path) =====
if not defined VENV set "VENV=%~dp0..\.venv"
set "BASE="
py -3 -c "import sys" >nul 2>&1 && set "BASE=py -3"
if not defined BASE python -c "import sys" >nul 2>&1 && set "BASE=python"
if not defined BASE python3 -c "import sys" >nul 2>&1 && set "BASE=python3"
if not defined BASE (
  echo [ERROR] No working Python found. Install it from python.org and tick "Add python.exe to PATH"
  pause
  exit /b 1
)
echo [INFO] .venv does not work, rebuilding it with the system Python: %BASE%
%BASE% -c "import sys; print('       ' + sys.executable + '  ' + sys.version.split()[0])"

REM ===== 3) Rebuild .venv and install packages =====
if exist "%VENV%" rmdir /s /q "%VENV%"
%BASE% -m venv "%VENV%"
if errorlevel 1 (
  echo [ERROR] Failed to create .venv
  pause
  exit /b 1
)
set "PY=%VENV%\Scripts\python.exe"
"%PY%" -m pip install --upgrade pip >nul 2>&1
set "REQ="
for %%r in ("requirements.txt" "..\requirements.txt" "..\..\requirements.txt") do (
  if not defined REQ if exist "%%~r" set "REQ=%%~fr"
)
if defined REQ (
  echo [INFO] Installing packages: %REQ%
  "%PY%" -m pip install -r "%REQ%"
) else (
  echo [WARN] requirements.txt not found, packages are not installed. If the service is missing packages, run install_env.bat again
)

REM ===== 4) Start the service =====
:run
echo Using %PY%
"%PY%" prep_server.py --port 8777 --keep-days 1
pause
exit /b

REM ----- Subroutine: test whether a .venv can run -----
:tryvenv
if not defined VENV set "VENV=%~1"
"%~1\Scripts\python.exe" -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=%~1\Scripts\python.exe"
exit /b
