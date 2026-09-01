@echo off
REM ============================================================================
REM clean_aeve.bat  —  CONSERVATIVE cleanup for D:\Aeve
REM
REM Removes ONLY unambiguous trash: build/caches + the game-demo artifacts your
REM own notes marked as the only files "unambiguously safe to remove."
REM
REM It deliberately does NOT touch any benchmark fixture or input, because a
REM bench script reads them by path. Left ALONE on purpose:
REM   ceval.c, cpython_ceval.c, cpython_main_ceval.c, frame.py,
REM   massive_file.py, massive_identical_target.py, identical_target.py,
REM   stress_target*.py, stress_*.py, connectionpool.py, new_http.py,
REM   *.txt (payloads/patches/prompts), payload*.json, patch*.py, bench_*.py,
REM   and every source/config file.
REM
REM Put this in D:\Aeve and run it. Review the list above first.
REM ============================================================================
setlocal
cd /d "%~dp0"

echo Removing Python/pytest caches...
for /d /r %%d in (__pycache__) do @if exist "%%d" rd /s /q "%%d"
if exist ".pytest_cache"        rd /s /q ".pytest_cache"
if exist ".aider.tags.cache.v4" rd /s /q ".aider.tags.cache.v4"
if exist "aeve.egg-info"        rd /s /q "aeve.egg-info"
del /s /q *.pyc >nul 2>&1

echo Removing game-demo artifacts (the only files marked unambiguously safe)...
for %%f in (mario.cpp mario_simple.cpp tetris.cpp tetris.exe README_TETRIS.md) do @if exist "%%f" del /q "%%f"

echo.
echo Done. Caches + game files removed; every benchmark fixture left untouched.
echo (For anything beyond this, review by hand — too much in the root looks like
echo  trash but is actually an edit-benchmark input.)
endlocal
