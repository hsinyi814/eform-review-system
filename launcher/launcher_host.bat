@echo off
REM Called by Chrome (Native Messaging). Do not double-click.
REM ASCII only and no echo: stdout is read by Chrome.
if exist "%~dp0..\.venv\Scripts\python.exe" goto venv
python -u "%~dp0launcher.py" %*
exit /b
:venv
"%~dp0..\.venv\Scripts\python.exe" -u "%~dp0launcher.py" %*
