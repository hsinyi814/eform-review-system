@echo off
REM Start the handwriting-recognition service and results page http://127.0.0.1:8778 (keep this window open).
REM It picks up cases whose preprocessing is done; the model service (start_llama.bat) can start later,
REM recognition begins once it is up.
REM Keep this file ASCII only: Chinese text in a .bat can be mis-parsed by cmd.exe.
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

REM Find .venv and run it once to make sure it works (a .venv copied from another PC, or whose Python was removed/upgraded, will not)
set "PY="
set "BROKEN="
for %%d in (".venv" "..\.venv" "..\..\.venv") do (
  if not defined PY if exist "%%~d\Scripts\python.exe" call :tryvenv "%%~fd"
)
if defined PY goto run

REM The path may contain parentheses (e.g. Program Files (x86)), so no ( ) blocks here
if not defined BROKEN goto novenv
echo [ERROR] The .venv that was found does not work: %BROKEN%
echo         It may have been copied from another PC, or the Python that created it was removed or upgraded.
echo         Run eform-v11\eform-prep-server\install_env.bat to rebuild it (shared by preprocessing and recognition).
pause
exit /b 1
:novenv
echo [ERROR] .venv not found. Run eform-v11\eform-prep-server\install_env.bat first (shared by preprocessing and recognition).
pause
exit /b 1

:run
REM When started by the extension's launcher (EFORM_LAUNCHER), do not open the results page here: the extension opens it
if not defined EFORM_LAUNCHER start "" http://127.0.0.1:8778/
"%PY%" hwr_server.py --port 8778
pause
exit /b

REM ----- Subroutine: test whether a .venv can run -----
:tryvenv
"%~1\Scripts\python.exe" -c "import sys" >nul 2>&1
if errorlevel 1 goto tvbad
set "PY=%~1\Scripts\python.exe"
exit /b
:tvbad
if not defined BROKEN set "BROKEN=%~1"
exit /b
