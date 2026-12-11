@echo off
REM Install llama.cpp (the inference program that runs PaddleOCR-VL-1.5; CPU is enough, no graphics card needed).
REM PaddleOCR-VL needs a build from February 2026 (b8110) or later.
REM Keep this file ASCII only: Chinese text in a .bat can be mis-parsed by cmd.exe.
chcp 65001 >nul
where llama-server >nul 2>nul && (echo llama-server is already installed: & llama-server --version & (if not defined EFORM_SETUP pause) & exit /b 0)
where winget >nul 2>nul || goto manual
echo Installing llama.cpp with winget ...
winget install llama.cpp --accept-source-agreements --accept-package-agreements || goto manual
echo.
if defined EFORM_SETUP (echo Installed.& exit /b 0)
echo Installed. Close this window and open a new one so PATH takes effect, then run start_llama.bat
pause
exit /b 0
:manual
echo.
echo Could not install automatically with winget. Please install manually:
echo   1. Download the latest llama-*-bin-win-cpu-x64.zip from https://github.com/ggml-org/llama.cpp/releases
echo   2. Unzip it into the eform-hwr\llama\ folder (llama-server.exe must be directly inside)
echo   3. Run start_llama.bat again
pause
