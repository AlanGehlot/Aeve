@echo off
REM ===========================================================================
REM  run_sweep.bat -- CAN THE LIST BE SHORTENED WITHOUT LOSING 48/48?
REM
REM  Presence is solved: 48/48 on ansible, held-out wording and control alike.
REM  The list handed over is a few thousand lines, so the question before any
REM  ranking work is whether the standard filters shorten it for free.
REM
REM  Measured on the 343-file stand-in, they do not:
REM
REM    config                              present   median list
REM    baseline                              20/20       100,230
REM    drop-tests                            20/20       100,230   (no-op)
REM    min-hit 2                             18/20        51,940
REM    real-hit 1                            12/20        65,451
REM    real-hit 2                             2/20        21,340
REM    floor only when derivation is thin    17/20        71,676
REM
REM  Every filter that halves the list costs presence, because the keyword
REM  floor is the same mechanism that makes `return false` and
REM  `except indexerror :` reachable at all. Length and presence are one knob.
REM
REM  But the stand-in has no working component names -- 14 of its 20 cases are
REM  unscoped, so its lists are 100,000 lines and the tradeoff is measured in
REM  the wrong regime. ansible has real scopes and 4,000-line lists. This runs
REM  the same sweep there, where the answer actually applies.
REM
REM  EVERY FLAG DEFAULTS TO OFF. Run 1 is exactly today's behaviour.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\sweep.log"
set "TEEPY=%CD%\c2e_tee.py"
set "SOURCE=D:\ansible-devel"
set "CORPUS=D:\_holdout_corpus"
set "CASES=cases-holdout50-fresh.json"
if exist "%LOG%" del "%LOG%"

call :say "=== 1/7  mirroring (your repo is read-only) ==="
call :run python -u mirror_repo.py "%SOURCE%" "%CORPUS%"
if errorlevel 1 goto :finish

call :say "=== 2/7  planting the same 50 bugs (seed 404) ==="
call :run python -u plant_bugs.py %CORPUS% --n 50 --out cases-holdout50.json --seed 404 --phrasing varied --force
if errorlevel 1 goto :finish
call :run python -u holdout_symptoms.py cases-holdout50.json %CASES% 5

call :say "=== 3/7  BASELINE - today's behaviour, expect 48/48 ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 500 --run 8 --score --hop 0.5

call :say "=== 4/7  drop tests ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 500 --run 8 --score --hop 0.5 --drop-tests

call :say "=== 5/7  min-hit 2 ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 500 --run 8 --score --hop 0.5 --min-hit 2

call :say "=== 6/7  real-hit 1 (one non-keyword token) ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 500 --run 8 --score --hop 0.5 --real-hit 1

call :say "=== 7/7  min-hit 2 + drop tests ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 500 --run 8 --score --hop 0.5 --min-hit 2 --drop-tests

call :say "=== cleanup ==="
call :run python -u mirror_repo.py --clean "%CORPUS%"

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #
echo #  Compare the PRESENT ANYWHERE and LIST LENGTH lines across the five
echo #  runs. Anything that shortens the list while holding 48/48 is worth
echo #  keeping; anything that costs even one case is not, since presence
echo #  is the thing the ranking work will be built on top of.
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
