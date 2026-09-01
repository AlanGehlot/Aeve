@echo off
setlocal enableextensions
title Aeve (browser mode)

REM ============================================================================
REM  Aeve launcher (browser fallback)
REM  Use this if the desktop window does not open. It starts the server and
REM  opens Aeve in your default web browser instead.
REM ============================================================================

set "AEVE_DIR=D:\Aeve"
set "VENV_PY=%AEVE_DIR%\.venv\Scripts\python.exe"
set "AEVE_PORT=8000"

cd /d "%AEVE_DIR%" 2>nul
if errorlevel 1 (
    echo Could not find %AEVE_DIR%. Edit AEVE_DIR in this file.
    pause & exit /b 1
)

if not exist "%VENV_PY%" (
    echo Environment not set up yet. Run "Start Aeve.bat" once first.
    pause & exit /b 1
)

echo Starting the Aeve server on http://127.0.0.1:%AEVE_PORT% ...
start "Aeve Server" /min "%VENV_PY%" aeve_server.py
echo Waiting for it to come up...
timeout /t 4 /nobreak >nul
start "" "http://127.0.0.1:%AEVE_PORT%"
echo.
echo Aeve is running in your browser. Closing this window leaves the server
echo running; to stop it, close the minimised "Aeve Server" window.
echo.
pause
endlocal
