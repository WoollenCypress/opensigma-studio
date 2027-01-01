@echo off
title OpenSigma Studio - Easy ESP32-S3 Setup
cd /d "%~dp0"

where py >nul 2>&1
if %errorlevel%==0 (
    py -3 "%~dp0install_opensigma.py"
    exit /b %errorlevel%
)

where python >nul 2>&1
if %errorlevel%==0 (
    python "%~dp0install_opensigma.py"
    exit /b %errorlevel%
)

echo.
echo ERROR: Python 3 was not found on this PC.
echo Please install Python 3 from https://www.python.org/downloads/
echo (or open flash.html in Google Chrome / Microsoft Edge for 1-click browser install).
echo.
pause
exit /b 1
