@echo off
REM ===========================================================================
REM  run_hop.bat -- PRESENCE, NOT RANKING.
REM
REM  The question is only: does the buggy line appear in the list at all.
REM
REM  Measured on the 343-file stand-in (which has NO working component names,
REM  so the scope never bites and the hop fans out over everything):
REM
REM      before today                              0/20
REM      + english -> structure tokens             7/20
REM      + containment hop (contains/container)   14/20
REM      + hop upward as well as downward         19/20
REM      + boundary words -> comparison tokens    20/20
REM
REM  ha_core is the real test: its component names work (19/20 target files
REM  land in a ~25-file scope), so the same hop should reach the line while the
REM  list stays in the hundreds instead of the tens of thousands.
REM
REM  Four configurations off ONE corpus build. Read the CAUGHT lines as
REM  PRESENCE -- at --top 500 a "CAUGHT" means it was in the list, not that it
REM  ranked well.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\hop.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
if exist "%LOG%" del "%LOG%"

call :say "=== 1/6  restoring the corpus ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .

call :say "=== 2/6  planting 20 bugs (same seed 91 as run_select) ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases-select.json --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 3/6  BASELINE - no hop, no structure words would be old code ==="
call :run python -u c2e_web.py %CORPUS% --cases cases-select.json --style vague --select --top 500 --run 8 --score

call :say "=== 4/6  + CONTAINMENT HOP (downward only) ==="
call :run python -u c2e_web.py %CORPUS% --cases cases-select.json --style vague --select --top 500 --run 8 --score --hop 0.5

call :say "=== 5/6  + HOP BOTH WAYS  <-- expected best presence ==="
call :run python -u c2e_web.py %CORPUS% --cases cases-select.json --style vague --select --top 500 --run 8 --score --hop 0.5 --both

call :say "=== 6/6  + TWO HOPS BOTH WAYS (widest net) ==="
call :run python -u c2e_web.py %CORPUS% --cases cases-select.json --style vague --select --top 500 --run 8 --score --hop 0.5 --hops 2 --both

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #  Four CAUGHT n/20 lines. That is PRESENCE. Ranking comes after.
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
