@echo off
setlocal EnableDelayedExpansion
REM Start the local handwriting model PaddleOCR-VL-1.5 (llama.cpp).
REM Listens on 127.0.0.1:8080 only; data never leaves this computer.
REM   - If eform-hwr\models\ has the two .gguf files, use them (offline PCs).
REM   - Otherwise use the llama.cpp cache filled by the first-time setup (offline, no download).
REM   - Only if the model is not in the cache (setup could not download it) download it now.
REM NOTE: this file is ASCII only on purpose. Chinese text in a UTF-8 .bat
REM       can be mis-parsed by cmd.exe on Traditional Chinese Windows.
cd /d "%~dp0"

set "LS="
where llama-server >nul 2>nul && set "LS=llama-server"
if not defined LS if exist "%~dp0..\llama\llama-server.exe" set "LS=%~dp0..\llama\llama-server.exe"
if not defined LS if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\llama-server.exe" set "LS=%LOCALAPPDATA%\Microsoft\WinGet\Links\llama-server.exe"
if not defined LS (
  echo [ERROR] llama-server not found. Run setup_llama.bat first,
  echo         or unzip llama.cpp into the eform-hwr\llama\ folder.
  pause
  exit /b 1
)

set "MODEL="
set "MMPROJ="
for %%f in ("%~dp0..\models\*.gguf") do (
  echo %%~nxf | findstr /i "mmproj" >nul && set "MMPROJ=%%~ff" || set "MODEL=%%~ff"
)

if defined MODEL if defined MMPROJ (
  echo Using local model: !MODEL!
  "%LS%" -m "!MODEL!" --mmproj "!MMPROJ!" --host 127.0.0.1 --port 8080 --temp 0 -c 8192 --device none
  goto end
)

echo Using cached model PaddlePaddle/PaddleOCR-VL-1.5-GGUF (downloaded by the first-time setup)
"%LS%" -hf PaddlePaddle/PaddleOCR-VL-1.5-GGUF --offline --host 127.0.0.1 --port 8080 --temp 0 -c 8192 --device none
if not errorlevel 1 goto end
echo.
echo The model is not in the cache yet (the first-time setup could not download it).
echo Downloading it now - keep the network connected. This happens only once.
"%LS%" -hf PaddlePaddle/PaddleOCR-VL-1.5-GGUF --host 127.0.0.1 --port 8080 --temp 0 -c 8192 --device none

:end
pause
