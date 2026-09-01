@echo off
REM ===========================================================================
REM  run_dirs.bat -- DOES A PATH-ONLY DIRECTORY ANSWER HELP?
REM
REM  Standing in for the API model. `dir_pick.py` reads the symptom string and
REM  the file PATHS -- nothing else, no file is ever opened -- and writes one
REM  directory list PER CASE, the shape a model would return. A global --dirs
REM  was wrong for nineteen of twenty cases, which is why the earlier run was
REM  a silent no-op.
REM
REM  --dirs IS A GATE. If the target's directory is not listed, that case goes
REM  to zero and no downstream ranking can recover it. So watch PRESENT
REM  ANYWHERE, not just PRINTED WITHIN: run 3 must stay 20/20 or the chooser
REM  is throwing away answers to buy depth, which is the trade this project
REM  has rejected every previous time.
REM
REM  --prefer cannot do that. It multiplies scores and admits nothing, so run 4
REM  is safe by construction and is the honest first thing to try.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\dirs.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
set "CASES=cases-select.json"
if exist "%LOG%" del "%LOG%"

call :say "=== 1/5  restoring and planting (seed 91, same as every run) ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .
call :run python -u plant_bugs.py %CORPUS% --n 20 --out %CASES% --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 2/5  choosing directories from PATHS ONLY ==="
call :run python -u dir_pick.py %CORPUS% --cases %CASES% --style vague --out logs/dirs.json

call :say "=== 3/5  BASELINE ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 50 --run 8 --score --hop 0.5

call :say "=== 4/5  --prefer only (safe: ordering, admits nothing) ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 50 --run 8 --score --hop 0.5 --dirs-file logs/dirs.json --prefer-w 3.0

call :say "=== 5/5  same, plus --func 0.0 ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 50 --run 8 --score --hop 0.5 --dirs-file logs/dirs.json --func 0.0

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #
echo #  Each case now prints a "--dirs" and "--prefer" line under its
echo #  scope line. If those lines are absent, the flags did nothing and
echo #  the run is another baseline -- that is the check.
echo ####################################################################
endlocal
pause
exit /b

:say
echo.>> "%LOG%"
echo %~1
echo %~1 >> "%LOG%"
exit /b

:note
echo %~1
echo %~1 >> "%LOG%"
exit /b

:run
python -u "%TEEPY%" "%LOG%" -- %*
if errorlevel 1 call :note "   [above step exited non-zero]"
exit /b
