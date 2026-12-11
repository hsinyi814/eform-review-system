@echo off
setlocal
REM Install the eform launcher (once per PC; run again after moving the eform-v11 folder).
REM Lets the extension start/stop the three local services. Writes to HKCU only, no admin needed.
REM Keep this file ASCII only: Chinese text in a .bat can be mis-parsed by cmd.exe.
REM All messages (in Chinese) are printed by launcher.py.
cd /d "%~dp0"
set "PY="
if exist "%~dp0..\.venv\Scripts\python.exe" set "PY=%~dp0..\.venv\Scripts\python.exe"
if not defined PY python -c "import sys" >nul 2>&1 && set "PY=python"
if not defined PY goto nopy
"%PY%" "%~dp0launcher.py" --install oamlnehndhfebnenokjlmgeekjkoegeh
set "RC=%errorlevel%"
if not defined EFORM_SETUP pause
exit /b %RC%
:nopy
echo [ERROR] Python not found. Run eform-v11\eform-prep-server\install_env.bat first.
pause
exit /b 1
