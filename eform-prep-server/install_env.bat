@echo off
REM First-time setup: create .venv in the eform folder and install the packages shared by
REM preprocessing and handwriting recognition (eform-hwr). Needs internet, about 1-2 minutes.
REM Keep this file ASCII only: Chinese text in a .bat can be mis-parsed by cmd.exe.
REM
REM v21.1: works on a PC that has no Python yet.
REM   1) A .venv copied from another PC does not work here (it points to that PC's Python) -> rebuilt.
REM   2) Python is looked for in PATH (py / python / python3) AND in the usual install folders,
REM      so a Python that was installed without "Add python.exe to PATH" is also found.
REM   3) No Python at all -> install Python 3.12 for this user automatically (winget; if winget is
REM      missing or fails, the official installer from python.org). No admin rights needed.
REM   Each candidate is actually run once, so the fake Microsoft Store shortcut is skipped.
chcp 65001 >nul
cd /d "%~dp0.."
set "PY="
set "BASE="
set "PY_URL=https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"

REM ===== 1) .venv already exists: check that it still works on THIS PC =====
if exist ".venv\Scripts\python.exe" call :tryvenv
if defined PY goto install

REM ===== 2) Find a working Python 3.11+ on this PC =====
call :findpy
if defined BASE goto havepy

REM ===== 3) No Python: install Python 3.12 automatically =====
echo.
echo No working Python found on this PC. Installing Python 3.12 automatically (about 1-3 minutes) ...
call :installpy
call :findpy
if defined BASE goto havepy
echo.
echo [ERROR] No working Python found, and the automatic install did not succeed.
echo         Install Python 3.12 from python.org, tick "Add python.exe to PATH", then run this file again.
if not defined EFORM_SETUP pause
exit /b 1

:havepy
echo Using Python: "%BASE%"
"%BASE%" -c "import sys; print('  ' + sys.version.split()[0])"
if not exist ".venv" goto mkvenv
echo The existing .venv does not work on this PC (it was made on another PC). Deleting and rebuilding it ...
rmdir /s /q ".venv"
if exist ".venv" (
  echo [ERROR] Could not delete the old .venv. Close every eform window, then run this file again.
  if not defined EFORM_SETUP pause
  exit /b 1
)
:mkvenv
echo Creating virtual environment .venv ...
"%BASE%" -m venv .venv
if errorlevel 1 goto venvfail
set "PY=.venv\Scripts\python.exe"
call :tryvenv
if defined PY goto install
:venvfail
echo [ERROR] Failed to create .venv
if not defined EFORM_SETUP pause
exit /b 1

:install
REM ===== 4) Install packages (already-installed ones are skipped; only missing ones are added) =====
"%PY%" -m pip install --upgrade pip
"%PY%" -m pip install -r eform-prep-server\requirements.txt
if errorlevel 1 goto pipfail
"%PY%" -c "import cv2, pypdfium2, PIL, opencc; print('OpenCV', cv2.__version__, '/ SIFT', hasattr(cv2, 'SIFT_create'), '/ OpenCC OK')"
if errorlevel 1 goto pipfail
echo.
echo Done. Preprocessing and handwriting recognition share this environment.
if defined EFORM_SETUP exit /b 0
echo Next: install llama.cpp and the model as described in the guide.
pause
exit /b 0
:pipfail
echo [ERROR] Installing the Python packages failed (see the messages above; check the internet connection).
if not defined EFORM_SETUP pause
exit /b 1


REM ----- Subroutine: does .venv\Scripts\python.exe run on this PC? (sets PY, or clears it) -----
:tryvenv
set "PY="
".venv\Scripts\python.exe" -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=.venv\Scripts\python.exe"
exit /b 0

REM ----- Subroutine: find a working Python 3.11+ (sets BASE to the full path of python.exe) -----
:findpy
set "BASE="
call :trycmd py -3
if not defined BASE call :trycmd python
if not defined BASE call :trycmd python3
if defined BASE exit /b 0
REM Installed but not in PATH (or installed just now, so this window still has the old PATH)
for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined BASE if exist "%%~fd\python.exe" call :trycmd "%%~fd\python.exe"
for /d %%d in ("%ProgramFiles%\Python3*") do if not defined BASE if exist "%%~fd\python.exe" call :trycmd "%%~fd\python.exe"
for /d %%d in ("%SystemDrive%\Python3*") do if not defined BASE if exist "%%~fd\python.exe" call :trycmd "%%~fd\python.exe"
exit /b 0

REM ----- Subroutine: run the given command once; if it is Python 3.11+, BASE = its python.exe -----
REM   "call" in front keeps cmd from stripping the quotes of a quoted path inside for /f
:trycmd
set "FOUND="
for /f "usebackq delims=" %%x in (`call %* -c "import sys; print(sys.executable if sys.version_info[:2] >= (3, 11) else '')" 2^>nul`) do set "FOUND=%%x"
if not defined FOUND exit /b 0
if exist "%FOUND%" set "BASE=%FOUND%"
exit /b 0

REM ----- Subroutine: install Python 3.12 for the current user (no admin rights needed) -----
:installpy
where winget >nul 2>&1
if errorlevel 1 goto dlpy
echo Installing Python 3.12 with winget ...
winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
call :findpy
if defined BASE exit /b 0
echo winget did not install Python. Trying the official installer from python.org ...
:dlpy
set "PYI=%TEMP%\eform-python-3.12-installer.exe"
if exist "%PYI%" del /q "%PYI%" >nul 2>&1
echo Downloading %PY_URL% ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri $env:PY_URL -OutFile $env:PYI"
if not exist "%PYI%" (
  echo [ERROR] Could not download the Python installer. Check the internet connection.
  exit /b 1
)
echo Installing Python 3.12 for this user (quiet, no admin rights needed) ...
"%PYI%" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_test=0
del /q "%PYI%" >nul 2>&1
exit /b 0
