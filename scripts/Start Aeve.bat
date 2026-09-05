@echo off
setlocal enableextensions
title Aeve
color 0f

REM ============================================================================
REM  Aeve launcher (desktop window)
REM  Double-click to start. Works from anywhere - it points at D:\Aeve below.
REM  First run builds a virtual environment and installs dependencies. Every run
REM  verifies the core packages are importable and repairs them if not, so a
REM  half-finished install fixes itself instead of leaving a dead server.
REM ============================================================================

set "AEVE_DIR=D:\Aeve"
set "VENV_PY=%AEVE_DIR%\.venv\Scripts\python.exe"

cd /d "%AEVE_DIR%" 2>nul
if errorlevel 1 (
    echo Could not find %AEVE_DIR%
    echo Edit this file and set AEVE_DIR to where your Aeve folder actually is.
    echo.
    pause
    exit /b 1
)

REM ---- create the venv if missing --------------------------------------------
if not exist "%VENV_PY%" (
    echo First run - creating virtual environment...
    where py >nul 2>&1
    if errorlevel 1 ( python -m venv .venv ) else ( py -3 -m venv .venv )
    if not exist "%VENV_PY%" (
        echo.
        echo ERROR: could not create the virtual environment.
        echo Install Python 3.9+ from https://www.python.org/downloads/ and tick
        echo "Add Python to PATH" during setup, then run this again.
        echo.
        pause
        exit /b 1
    )
)

REM ---- verify the core packages import; repair if not ------------------------
"%VENV_PY%" -c "import fastapi, uvicorn, litellm, webview, instructor, pydantic, tree_sitter, numpy, httpx, cryptography, click, mcp, dotenv, websockets, faiss" >nul 2>&1
if errorlevel 1 (
    echo Installing / repairing dependencies - this can take a few minutes...
    "%VENV_PY%" -m pip install --upgrade pip --quiet
    "%VENV_PY%" -m pip install -e .
    if errorlevel 1 (
        echo.
        echo ERROR: dependency installation failed. See the messages above.
        echo.
        pause
        exit /b 1
    )
    echo Dependencies ready.
    echo.
)


REM ---- start ollama if missing -----------------------------------------------
tasklist | findstr /i "ollama" >nul
if errorlevel 1 (
    echo Starting Ollama background service...
    start "" "%AEVE_DIR%\ollama.exe" serve
)

REM ---- open a live-log window ------------------------------------------------
REM  A second window that FOLLOWS the background log in real time - graph builds,
REM  semantic search, model calls, warnings and errors - so nothing happens
REM  silently. Read-only and safe to close any time; it does not affect the app.
REM  The path rides in AEVE_LOG so a space in the username can't break quoting.
set "AEVE_LOG=%USERPROFILE%\.aeve\logs\aeve.log"
start "Aeve - Live Logs" powershell -NoExit -ExecutionPolicy Bypass -Command "$log = $env:AEVE_LOG; $Host.UI.RawUI.WindowTitle = 'Aeve - Live Logs'; Write-Host 'Live Aeve log - everything happening in the background. Safe to close this window.' -ForegroundColor Cyan; Write-Host $log -ForegroundColor DarkGray; while (-not (Test-Path -LiteralPath $log)) { Start-Sleep -Milliseconds 400 }; while ($true) { try { Get-Content -LiteralPath $log -Tail 40 -Wait } catch { Start-Sleep -Seconds 1 } }"

REM ---- launch ----------------------------------------------------------------
echo Starting Aeve...
"%VENV_PY%" aeve_desktop.py
if errorlevel 1 (
    echo.
    echo Aeve exited with an error - the messages above explain why.
    echo If no window appeared, try "Start Aeve (browser).bat".
    echo.
    pause
)
endlocal

