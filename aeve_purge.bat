@echo off
setlocal
REM  Deletes old_depreciated\ permanently.
REM  .orig and .rej files are gitignored, so git will NOT bring them back.
REM  Run aeve_reorg.bat first, then your tool, and only then this.
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\old_depreciated\" ( echo Nothing to purge. & exit /b 0 )
echo About to permanently delete:
echo   %ROOT%\old_depreciated
echo.
dir /b /s "%ROOT%\old_depreciated" | find /c /v "" > "%TEMP%\_n.txt"
set /p N=<"%TEMP%\_n.txt"
del "%TEMP%\_n.txt" >nul 2>&1
echo   %N% entries.
choice /c YN /m "Delete it"
if errorlevel 2 ( echo Cancelled. & exit /b 0 )
rmdir /s /q "%ROOT%\old_depreciated"
echo Deleted.
endlocal
