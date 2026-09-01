@echo off
setlocal
cd /d D:\Aeve

echo Using Aeve's venv (litellm + your API keys) if present...
if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else (
    set "PY=python"
)

echo Ensuring locator deps (skips if present)...
%PY% -m pip install --quiet --disable-pip-version-check tree-sitter-language-pack rank_bm25 rapidfuzz flashrank

where rg >nul 2>&1 && (echo [ok] ripgrep found) || (echo [note] ripgrep NOT installed - slower Python prefilter. winget install BurntSushi.ripgrep.MSVC)

echo.
echo Running translate -^> retrieve -^> verify over D:\ha_core using your Aeve model...
%PY% run_locate.py > locate_results.txt 2>&1

echo.
echo ============================================================
echo Done. Full results saved to:  D:\Aeve\locate_results.txt
echo ============================================================
type locate_results.txt
echo.
pause
endlocal
