@echo off
setlocal
REM ===================================================================
REM  Aeve -- finish the deprecation that aeve_reorg.bat started, and say
REM  plainly whether the Rust binary is actually current.
REM
REM  aeve_reorg.bat listed five engine files to retire and moved four:
REM  code2english.py, c2e_check.py, c2e_doctor.py and c2e_eval.py are in
REM  old_deprecated\engine\. c2e_rustload.py is NOT -- it is still in
REM  engine\, and it is dead: nothing imports it, and the only two places
REM  that name it are comments describing it as the mistake rust_web.py
REM  replaced.
REM
REM  It also drops the stale corpus caches. .c2e_web_files_*.pkl is a file
REM  list keyed on a corpus signature; one from a corpus that no longer
REM  exists caused two false alarms in testing -- a CONTAINS count that
REM  disagreed with the index (7117 vs 5140) and an attribute check that
REM  failed 16 of 18. Both went away when it was cleared. They rebuild.
REM
REM  THE FOLDER IS WHICHEVER ONE YOU ALREADY HAVE. aeve_reorg.bat spelled
REM  it old_depreciated and the repo has old_deprecated; this uses the one
REM  that exists rather than making a third.
REM
REM  Run from the repo root.
REM ===================================================================

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\engine" (
  echo ERROR: no engine\ under "%ROOT%". Put this .bat in the repo root.
  exit /b 1
)

set "DEP=%ROOT%\old_deprecated"
if exist "%ROOT%\old_depreciated\" set "DEP=%ROOT%\old_depreciated"
if not exist "%DEP%\engine\" mkdir "%DEP%\engine"

echo.
echo === repo root  : %ROOT%
echo === retiring to: %DEP%
echo.

REM --- 1. the dead module ---------------------------------------------
if not exist "%ROOT%\engine\c2e_rustload.py" goto :nomove
if exist "%DEP%\engine\c2e_rustload.py" (
  echo   already retired, leaving both alone: c2e_rustload.py
  goto :nomove
)
move /y "%ROOT%\engine\c2e_rustload.py" "%DEP%\engine\" >nul
if errorlevel 1 (
  echo   ** COULD NOT MOVE c2e_rustload.py -- is a python process holding it?
) else (
  echo   moved   engine\c2e_rustload.py  -^>  old_deprecated\engine\
)
:nomove

REM --- 2. stale caches -------------------------------------------------
echo.
if exist "%ROOT%\engine\.c2e_web_files_*.pkl" (
  del /q "%ROOT%\engine\.c2e_web_files_*.pkl" && echo   deleted engine\.c2e_web_files_*.pkl
) else (
  echo   no .c2e_web_files_*.pkl to delete
)
if exist "%ROOT%\engine\.c2e_dict_*.pkl" (
  del /q "%ROOT%\engine\.c2e_dict_*.pkl" && echo   deleted engine\.c2e_dict_*.pkl
) else (
  echo   no .c2e_dict_*.pkl to delete
)

REM --- 3. which crates are live, and are they built --------------------
echo.
echo === live crates
python "%ROOT%\engine\rust_paths.py"

echo.
echo === is the binary newer than its source?
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$exe='%ROOT%\engine\c2e_index\target\release\c2e_index.exe';" ^
  "$src='%ROOT%\engine\c2e_index\src';" ^
  "if(-not (Test-Path $exe)){ Write-Host '  NO BINARY at' $exe; exit 1 }" ^
  "$b=(Get-Item $exe).LastWriteTime;" ^
  "$n=@(Get-ChildItem $src -Filter *.rs | Where-Object { $_.LastWriteTime -gt $b });" ^
  "if($n.Count -gt 0){ $n | ForEach-Object { Write-Host ('  STALE: ' + $_.Name + ' is newer than the binary') }; exit 1 }" ^
  "else { Write-Host '  binary is up to date with src\*.rs'; exit 0 }"

if errorlevel 1 (
  echo.
  echo   THE BINARY DOES NOT CONTAIN YOUR LATEST CHANGES.
  echo   Every Rust fast path falls back to Python -- silently -- until you run:
  echo.
  echo     cd %ROOT%\engine\c2e_index ^&^& cargo build --release
  echo.
)

echo Done.
endlocal
