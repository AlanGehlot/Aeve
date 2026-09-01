@echo off
setlocal enableextensions
title Aeve - enable semantic memory
set "AEVE_DIR=D:\Aeve"
set "VENV_PY=%AEVE_DIR%\.venv\Scripts\python.exe"
cd /d "%AEVE_DIR%" 2>nul || ( echo Could not find %AEVE_DIR%. & pause & exit /b 1 )
if not exist "%VENV_PY%" ( echo Run "Start Aeve.bat" once first. & pause & exit /b 1 )
echo This installs faiss + sentence-transformers (pulls in PyTorch, ~2 GB).
echo Aeve works without it - this only adds semantic memory search.
echo.
choice /m "Install now"
if errorlevel 2 exit /b 0
"%VENV_PY%" -m pip install -e ".[memory]"
echo.
if errorlevel 1 ( echo Install failed - see above. ) else ( echo Done. Restart Aeve. )
pause
endlocal
