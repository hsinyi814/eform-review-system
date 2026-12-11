@echo off
setlocal
REM eform first-time setup: one double-click installs everything (once per PC).
REM   1) Python packages (.venv)   2) llama.cpp   3) handwriting model   4) launcher
REM   The model is downloaded here, so the one-click run never has to download it
REM   (it only downloads as a fallback if step 3 failed). Running this file again is safe.
REM Keep this file ASCII only: Chinese text in a .bat can be mis-parsed by cmd.exe.
REM All Chinese messages are in launcher\setup_messages.txt.
chcp 65001 >nul
cd /d "%~dp0"
set "EFORM_SETUP=1"
set "MSG=%~dp0launcher\setup_messages.txt"
set "WARN="

call :say intro
echo.
call :say step1
call "%~dp0eform-prep-server\install_env.bat"
if errorlevel 1 goto fail1

echo.
call :say step2
call "%~dp0eform-hwr\server\setup_llama.bat"
REM winget puts llama-server here; this window has the old PATH, so add it by hand
set "PATH=%PATH%;%LOCALAPPDATA%\Microsoft\WinGet\Links"
set "LS="
for /f "delims=" %%p in ('where llama-server 2^>nul') do if not defined LS set "LS=%%p"
if not defined LS if exist "%~dp0eform-hwr\llama\llama-server.exe" set "LS=%~dp0eform-hwr\llama\llama-server.exe"
if not defined LS set "WARN=1"
if not defined LS call :say warn2

echo.
call :say step3
if not defined LS goto skip3
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0eform-hwr\server\download_model.ps1" -LS "%LS%"
if errorlevel 1 goto warn3
call :say ok3
goto step4
:skip3
call :say skip3
goto step4
:warn3
set "WARN=1"
call :say warn3

:step4
echo.
call :say step4
call "%~dp0launcher\install_launcher.bat"
if errorlevel 1 goto fail4

echo.
if defined WARN (call :say done_warn) else (call :say done_ok)
call :say next
pause
exit /b 0

:fail1
call :say fail1
pause
exit /b 1

:fail4
call :say fail4
pause
exit /b 1

:say
for /f "usebackq tokens=1* delims=|" %%a in (`findstr /b /c:"%~1|" "%MSG%"`) do echo %%b
exit /b
